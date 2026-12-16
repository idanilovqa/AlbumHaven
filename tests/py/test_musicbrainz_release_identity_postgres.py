"""Album release identity on real isolated PostgreSQL (Delivery 2, S1), rule by rule.

Each test owns a freshly migrated isolated database (schemas dropped and re-applied).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from music_app.services.musicbrainz_enrichment_worker import MusicBrainzEnrichmentChain
from music_app.services.musicbrainz_release_identity import MusicBrainzAlbumReleaseProcessor
from music_app.services.musicbrainz_release_identity_postgres import (
    JOB_KIND,
    MusicBrainzReleaseIdentityPostgresRepository,
)
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_artist_migration_postgres import (
    _apply_pre_delivery_migrations,
    _dedicated_database_urls_or_skip,
    _drop_application_schemas,
    apply_delivery_migrations,
    leave_setup_database_migrated,
)

pytestmark = pytest.mark.usefixtures("leave_setup_database_migrated")

NOW = datetime(2026, 11, 14, 12, 0, tzinfo=timezone.utc)
AMBER = "00000000-0000-4000-8000-0000000000a1"
OTHER = "00000000-0000-4000-8000-000000000099"
GROUP = "00000000-0000-4000-8000-0000000000b1"
RELEASE = "00000000-0000-4000-8000-0000000000c1"


def _seed(monkeypatch):
    setup_url, _runtime = _dedicated_database_urls_or_skip(monkeypatch)
    _drop_application_schemas(setup_url)
    _apply_pre_delivery_migrations(setup_url)
    isolatedPostgres.seed_bootstrap_owner_and_library(setup_url)
    with isolatedPostgres._connect(setup_url) as connection:
        apply_delivery_migrations(connection)
        library_id = connection.execute(
            "select library.libraries.id from app.bootstrap_owners join library.libraries"
            " on library.libraries.owner_account_id = app.bootstrap_owners.account_id"
            " where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'").fetchone()["id"]
        ids = {}
        for key, name in (("amber", "Amberline"), ("other", "Other"), ("unmatched", "Nobody")):
            ids[key] = connection.execute(
                "insert into library.local_artists (library_id, artist_key, name, metadata)"
                " values (%s, %s, %s, '{}'::jsonb) returning id", (library_id, f"rel-{key}", name)).fetchone()["id"]
        albums = {}
        for artist, album, title in (("amber", "cedar", "Amber Cedar"), ("amber", "harbor", "Harbor Field"),
                                     ("other", "else", "Elsewhere"), ("unmatched", "none", "Nothing")):
            albums[album] = connection.execute(
                "insert into library.local_albums (library_id, artist_id, album_key, title, release_year, metadata)"
                " values (%s, %s, %s, %s, 1993, '{}'::jsonb) returning id",
                (library_id, ids[artist], f"rel-{album}", title)).fetchone()["id"]
            for number in (1, 2):
                connection.execute(
                    "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
                    " track_number, duration_seconds, metadata) values (%s, %s, %s, %s, %s, 1, %s, 200, '{}'::jsonb)",
                    (library_id, albums[album], ids[artist], f"rel-{album}-{number}", f"Song {number}", number))
        connection.execute(
            "insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at)"
            " values (%s, 'Amberline', %s), (%s, 'Other', %s)", (AMBER, NOW, OTHER, NOW))
        for artist, mbid in (("amber", AMBER), ("other", OTHER)):
            connection.execute(
                "insert into library.local_artist_musicbrainz_matches (library_id, local_artist_id, artist_mbid, state,"
                " decision_source, confidence, evidence_summary, matcher_version, first_observed_at, last_observed_at,"
                " created_at, updated_at, selected_at, last_verified_at)"
                " values (%s, %s, %s, 'matched', 'automatic', 1, 'ok', 5, %s, %s, %s, %s, %s, %s)",
                (library_id, ids[artist], mbid, NOW, NOW, NOW, NOW, NOW, NOW))
    repository = MusicBrainzReleaseIdentityPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    return setup_url, repository, ids, albums


class FakeResolverClient:
    """Stands in for resolve_album_releases' mirror: the module function is patched."""


def _outcome(context):
    by_title = {album["title"]: album for album in context["albums"]}
    albums = []
    if "Amber Cedar" in by_title:
        albums.append({"local_album_id": by_title["Amber Cedar"]["id"], "local_title": "Amber Cedar", "state": "release",
                       "release_group_mbid": GROUP, "release_mbid": RELEASE, "disc_position": None,
                       "signals": ["track_count", "track_list", "year"], "diagnostic": None,
                       "main_disc": {"main_disc_count": 1, "source": "single_disc"},
                       "track_artists": [{"disc_number": 1, "track_number": 1, "artist": "Amberline",
                                          "artist_mbids": [AMBER]}]})
    if "Harbor Field" in by_title:
        albums.append({"local_album_id": by_title["Harbor Field"]["id"], "local_title": "Harbor Field", "state": "unresolved",
                       "release_group_mbid": None, "release_mbid": None, "disc_position": None, "signals": [],
                       "diagnostic": "tracks_differ"})
    if "Elsewhere" in by_title:
        albums.append({"local_album_id": by_title["Elsewhere"]["id"], "local_title": "Elsewhere", "state": "unresolved",
                       "release_group_mbid": None, "release_mbid": None, "disc_position": None, "signals": [],
                       "diagnostic": "no_title_match"})
    return {"classification": "complete", "albums": albums,
            "release_groups": {GROUP: {"id": GROUP, "title": "Amber Cedar", "primary_type": "Album",
                                       "secondary_types": [], "first_release_date": "1993-01-02",
                                       "genres": [{"name": "example genre", "count": 2}]}} if "Amber Cedar" in by_title else {},
            "releases": {RELEASE: {"id": RELEASE, "title": "Amber Cedar", "date": "1993-01-02", "barcode": "0000000000017",
                                   "release_group_id": GROUP, "artist_credit": [], "media": []}}
            if "Amber Cedar" in by_title else {}}


def _rows(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        return {row["album_key"]: row for row in connection.execute(
            "select album_key, state, release_group_mbid::text, release_mbid::text, diagnostic, main_disc_count,"
            " main_disc_source, track_artists, decision_source, artist_mbid::text"
            " from library.local_album_musicbrainz_releases").fetchall()}


def test_matched_artists_albums_get_a_release_or_a_stated_reason_and_nothing_else_changes(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: _outcome(context))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)

    # Only artists with an identity are queued; the unmatched one is not.
    assert repository.enqueue(reason="test", observed_at=NOW) == 2
    assert processor.process_next(worker_id="w")["state"] == "succeeded"
    assert processor.process_next(worker_id="w")["state"] == "succeeded"
    assert processor.process_next(worker_id="w") == {"processed": False, "state": "idle"}

    rows = _rows(setup_url)
    assert set(rows) == {"rel-cedar", "rel-harbor", "rel-else"}
    cedar = rows["rel-cedar"]
    assert (cedar["state"], cedar["release_group_mbid"], cedar["release_mbid"], cedar["artist_mbid"]) == (
        "release", GROUP, RELEASE, AMBER)
    assert (cedar["main_disc_count"], cedar["main_disc_source"]) == (1, "single_disc")
    assert cedar["track_artists"][0]["artist"] == "Amberline"
    assert (rows["rel-harbor"]["state"], rows["rel-harbor"]["diagnostic"]) == ("unresolved", "tracks_differ")
    with isolatedPostgres._connect(setup_url) as connection:
        group = connection.execute("select primary_type, genres from integration.musicbrainz_release_groups").fetchone()
        assert (group["primary_type"], group["genres"][0]["name"]) == ("Album", "example genre")
        assert connection.execute("select barcode from integration.musicbrainz_releases").fetchone()["barcode"] == \
            "0000000000017"
        # Remote releases never become local albums.
        assert connection.execute("select count(*) as n from library.local_albums").fetchone()["n"] == 4

    # Current decisions are not queued again; a changed artist match is.
    assert repository.enqueue(reason="test", observed_at=NOW) == 0
    processor.queue_artist(ids["amber"])
    with isolatedPostgres._connect(setup_url) as connection:
        assert connection.execute("select count(*) as n from ops.metadata_enrichment_jobs where job_kind = %s"
                                  " and state = 'queued'", (JOB_KIND,)).fetchone()["n"] == 1


def test_an_owners_manual_release_choice_is_never_replaced(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: _outcome(context))
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums limit 1").fetchone()["library_id"]
        connection.execute(
            "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, diagnostic,"
            " decision_source, matcher_version, observed_at) values (%s, 'rel-cedar', 'unresolved', 'title_only',"
            " 'manual', 1, %s)", (library_id, NOW))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    assert processor.process_next(worker_id="w")["state"] == "succeeded"
    assert (_rows(setup_url)["rel-cedar"]["decision_source"], _rows(setup_url)["rel-cedar"]["state"]) == (
        "manual", "unresolved")


def test_a_manual_decision_keeps_its_choice_and_gets_its_own_groups_years(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: _outcome(context))
    chosen = "00000000-0000-4000-8000-0000000000b2"
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums limit 1").fetchone()["library_id"]
        connection.execute(
            "insert into integration.musicbrainz_release_groups (mbid, title, first_release_date, refreshed_at)"
            " values (%s, 'Chosen Cedar', '1977-10-28', %s)", (chosen, NOW))
        connection.execute(
            "update library.local_albums set title = 'Amber Cedar (2011 Remaster)'"
            " where library_id = %s and album_key = 'rel-cedar'", (library_id,))
        connection.execute(
            "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
            " decision_source, matcher_version, observed_at) values (%s, 'rel-cedar', 'release_group', %s,"
            " 'manual', 1, %s)", (library_id, chosen, NOW))
    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: _outcome(
        {**context, "albums": [{**album, "title": album["title"].removesuffix(" (2011 Remaster)")}
                               for album in context["albums"]]}))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    assert processor.process_next(worker_id="w")["state"] == "succeeded"

    with isolatedPostgres._connect(setup_url) as connection:
        row = connection.execute(
            "select state, release_group_mbid::text, release_mbid::text, decision_source, original_year, edition_year,"
            " edition_kind from library.local_album_musicbrainz_releases where album_key = 'rel-cedar'").fetchone()
    # The owner's choice stands; only its years fill in, from the chosen group and the album's own title.
    assert (row["state"], row["release_group_mbid"], row["release_mbid"], row["decision_source"]) == (
        "release_group", chosen, None, "manual")
    assert (row["original_year"], row["edition_year"], row["edition_kind"]) == (1977, 2011, "remaster")


def test_an_automatic_decision_stores_its_groups_first_year(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: _outcome(context))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    assert processor.process_next(worker_id="w")["state"] == "succeeded"
    with isolatedPostgres._connect(setup_url) as connection:
        years = {row["album_key"]: (row["original_year"], row["edition_year"]) for row in connection.execute(
            "select album_key, original_year, edition_year from library.local_album_musicbrainz_releases")}
    assert years["rel-cedar"] == (1993, None)
    assert years["rel-harbor"] == (None, None)


def test_a_wrong_tag_year_is_proposed_to_the_edits_queue_until_it_matches(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: _outcome(context))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)

    def match(release_year):
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute("update library.local_albums set release_year = %s where album_key = 'rel-cedar'",
                               (release_year,))
        repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
        assert processor.process_next(worker_id="w")["state"] == "succeeded"
        with isolatedPostgres._connect(setup_url) as connection:
            return [(row["album_key"], row["field"], row["current_value"], row["proposed_value"], row["kind"])
                    for row in connection.execute(
                        "select album_key, field, current_value, proposed_value, kind"
                        " from library.local_album_musicbrainz_proposals order by album_key")]

    assert match(2011) == [("rel-cedar", "year", "2011", "1993", "original_year")]
    assert match(1993) == []


def test_a_reordered_release_proposes_its_track_order_per_album_until_the_files_match(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    edition = {}

    def outcome(context):
        found = _outcome(context)
        for album in found["albums"]:
            if album["local_title"] == "Amber Cedar":
                album["edition"] = edition
        return found

    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: outcome(context))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)

    def match(quality, pairing):
        edition.clear()
        edition.update({"match_quality": quality, "track_pairing": pairing, "track_order_differs": quality != "order_exact"})
        repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
        assert processor.process_next(worker_id="w")["state"] == "succeeded"
        with isolatedPostgres._connect(setup_url) as connection:
            return [(row["album_key"], row["field"], row["track_number"], row["current_value"], row["proposed_value"])
                    for row in connection.execute(
                        "select album_key, field, track_number, current_value, proposed_value"
                        " from library.local_album_musicbrainz_proposals where kind = 'track_order'"
                        " order by album_key, track_number, field")]

    swapped = [{"disc_number": 1, "track_number": 1, "release_disc": 1, "release_position": 2},
               {"disc_number": 1, "track_number": 2, "release_disc": 1, "release_position": 1}]
    assert match("reordered", swapped) == [("rel-cedar", "track_number", 1, "1", "2"),
                                           ("rel-cedar", "track_number", 2, "2", "1")]
    assert match("ambiguous", []) == [], "an uncertain pairing proposes no order"
    assert match("reordered", swapped) and match("order_exact", []) == [], "files in order: nothing left"
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into library.local_album_musicbrainz_proposals (library_id, album_key, field, disc_number,"
            " track_number, current_value, proposed_value, kind, observed_at)"
            " select library_id, album_key, 'track_number', 1, 2, '2', '5', 'sequence_title', %s"
            " from library.local_albums where album_key = 'rel-cedar'", (NOW,))
    assert match("reordered", swapped) == [], "a place another kind holds: the order is not proposed in part"



def test_an_album_whose_files_repeat_a_place_proposes_no_order_and_never_fails_its_batch(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    from music_app.services import musicbrainz_release_identity_postgres as writer
    swapped = [{"disc_number": 1, "track_number": 1, "release_disc": 1, "release_position": 2},
               {"disc_number": 1, "track_number": 2, "release_disc": 1, "release_position": 1}]
    # Two files of Harbor Field tagged disc 1, track 1.
    repeated = [{"disc_number": 1, "track_number": 1, "release_disc": 1, "release_position": 2},
                {"disc_number": 1, "track_number": 1, "release_disc": 1, "release_position": 1}]

    def outcome(context):
        found = _outcome(context)
        for album in found["albums"]:
            if album["local_title"] == "Harbor Field":
                album.update({key: value for key, value in found["albums"][0].items()
                              if key not in {"local_album_id", "local_title"}})
            album["edition"] = {"match_quality": "reordered", "track_order_differs": True,
                                "track_pairing": repeated if album["local_title"] == "Harbor Field" else swapped}
        return found

    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: outcome(context))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)

    def proposed():
        repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
        assert processor.process_next(worker_id="w")["state"] == "succeeded"
        with isolatedPostgres._connect(setup_url) as connection:
            return sorted({row["album_key"] for row in connection.execute(
                "select album_key from library.local_album_musicbrainz_proposals where kind = 'track_order'")})

    assert proposed() == ["rel-cedar"]
    # Whatever an album's moves, one that names a place twice is left out and the batch is stored.
    real = writer.track_order_proposals
    monkeypatch.setattr(writer, "track_order_proposals", lambda pairing, *, one_disc: 2 * real(swapped, one_disc=one_disc)
                        if pairing == repeated else real(pairing, one_disc=one_disc))
    assert proposed() == ["rel-cedar"]

def test_a_provider_failure_retries_the_job_and_stores_nothing(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    monkeypatch.setattr(module, "resolve_album_releases",
                        lambda context, client: {"classification": "provider_unavailable", "safe_error": "down"})
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    assert processor.process_next(worker_id="w")["state"] == "retry_wait"
    assert _rows(setup_url) == {}


def test_the_album_queue_waits_until_no_artist_job_is_due(monkeypatch):
    calls = []

    class Artists:
        def __init__(self):
            self.results = [{"processed": True, "state": "succeeded", "local_artist_id": 7},
                            {"processed": False, "state": "idle"}]

        def process_next(self, *, worker_id):
            calls.append("artist")
            return self.results.pop(0)

    class Albums:
        def queue_artist(self, local_artist_id):
            calls.append(("queue", local_artist_id))

        def process_next(self, *, worker_id):
            calls.append("album")
            return {"processed": True, "state": "succeeded"}

    combined = MusicBrainzEnrichmentChain(Artists(), Albums())
    combined.process_next(worker_id="w")
    combined.process_next(worker_id="w")
    assert calls == ["artist", ("queue", 7), "artist", "album"]


def test_album_details_name_the_last_main_disc_only_when_musicbrainz_decided(monkeypatch):
    from music_app.services.library_browse_postgres import _album_musicbrainz_release

    setup_url, repository, ids, albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module

    def outcome(context):
        result = _outcome(context)
        for album in result["albums"]:
            if album["state"] == "release":
                album["main_disc"] = {"main_disc_count": 2, "source": "original_release"}
        return result

    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: outcome(context))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    processor.process_next(worker_id="w")
    three_discs = [{"disc_number": 1}, {"disc_number": 2}, {"disc_number": 3}]
    with isolatedPostgres._connect(setup_url) as connection:
        release = _album_musicbrainz_release(connection, albums["cedar"], three_discs)
        assert (release["state"], release["release_mbid"], release["last_main_disc_number"]) == ("release", RELEASE, 2)
        assert release["track_artists"][0]["artist"] == "Amberline"
        assert release["type_label"] == "Album"
        connection.execute("update integration.musicbrainz_release_groups set secondary_types = '{Live}'")
        assert _album_musicbrainz_release(connection, albums["cedar"], three_discs)["type_label"] == "Live"
        # Every local disc is main: nothing to split.
        assert _album_musicbrainz_release(connection, albums["cedar"], three_discs[:2])["last_main_disc_number"] is None
        # Unresolved and undecided albums keep the local guess.
        assert _album_musicbrainz_release(connection, albums["harbor"], three_discs) is None
        assert _album_musicbrainz_release(connection, albums["none"], three_discs) is None


def test_album_details_link_the_musicbrainz_page_of_the_matched_release_or_group(monkeypatch):
    """Acceptance 2026-12-13: the server never sent release links, so Album Details showed none."""
    from music_app.services.library_browse_postgres import _album_release_pages

    setup_url, repository, ids, albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: _outcome(context))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    processor.process_next(worker_id="w")
    with isolatedPostgres._connect(setup_url) as connection:
        assert _album_release_pages(connection, albums["cedar"])[1] == [
            {"provider": "musicbrainz", "url": f"https://musicbrainz.org/release/{RELEASE}"}]
        connection.execute("update library.local_album_musicbrainz_releases set state = 'release_group',"
                           " release_mbid = null where release_mbid is not null")
        assert _album_release_pages(connection, albums["cedar"])[1] == [
            {"provider": "musicbrainz", "url": f"https://musicbrainz.org/release-group/{GROUP}"}]
        # The negative: an unresolved or undecided album links nothing.
        assert _album_release_pages(connection, albums["harbor"])[1] == []
        assert _album_release_pages(connection, albums["none"])[1] == []


def test_lost_track_artists_show_the_release_credit_and_readable_ones_stay():
    from music_app.services.library_browse_postgres import _apply_musicbrainz_track_artists

    album = {"album_artist": "試験楽団", "musicbrainz_release": {"track_artists": [
        {"disc_number": 1, "track_number": 1, "artist": "試験楽団"},
        {"disc_number": 1, "track_number": 2, "artist": "試験楽団 & Guest"}]},
        "track_rows": [{"disc_number": 1, "track_number": 1, "secondary_artist": "??"},
                       {"disc_number": 1, "track_number": 2, "secondary_artist": "??"},
                       {"disc_number": 1, "track_number": 3, "secondary_artist": "Someone"}],
        "tracks": [{"artist": "??"}]}
    rows = _apply_musicbrainz_track_artists(album)["track_rows"]
    assert [row["secondary_artist"] for row in rows] == [None, "試験楽団 & Guest", "Someone"]
    # The tags the editor reads are untouched.
    assert album["tracks"] == [{"artist": "??"}]
    assert _apply_musicbrainz_track_artists({"track_rows": [{"secondary_artist": "??"}]})["track_rows"] == [
        {"secondary_artist": "??"}]


def test_a_released_albums_sub_sections_are_stored_and_cleared_with_its_release(monkeypatch):
    """S8: sub-sections belong to a certainly matched release only."""
    from music_app.services.library_browse_postgres import _album_release_pages

    setup_url, repository, ids, albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    sections = [{"disc_number": 1, "track_number": 2, "section": "Where Paper Birds Rest"}]
    state = {"release": True}

    def outcome(context):
        result = _outcome(context)
        for album in result["albums"]:
            if album["state"] == "release":
                album["track_sections"] = sections
                if not state["release"]:
                    album.update(state="release_group", release_mbid=None, track_sections=[])
        return result

    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: outcome(context))
    clock = {"now": NOW}
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(),
                                                 now=lambda: clock["now"])
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    processor.process_next(worker_id="w")
    with isolatedPostgres._connect(setup_url) as connection:
        assert _album_release_pages(connection, albums["cedar"])[0] == sections
        assert _album_release_pages(connection, albums["harbor"])[0] == []
    state["release"] = False
    # The second comparison is due a minute later: the processor claims it then.
    clock["now"] = NOW + timedelta(minutes=1)
    repository.enqueue(reason="test", observed_at=NOW + timedelta(minutes=1), local_artist_id=ids["amber"], force=True)
    processor.process_next(worker_id="w")
    with isolatedPostgres._connect(setup_url) as connection:
        assert _album_release_pages(connection, albums["cedar"])[0] == []


def test_an_unavailable_discogs_check_keeps_the_headings_and_is_retried_until_answered(monkeypatch):
    """Hourly retries for a Discogs outage; a definitive answer ends them."""
    from music_app.services.library_browse_postgres import _album_release_pages

    setup_url, repository, ids, albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    sections = [{"disc_number": 1, "track_number": 2, "section": "Where Paper Birds Rest"}]
    state = {"unavailable": False}

    def outcome(context):
        result = _outcome(context)
        for album in result["albums"]:
            if album["state"] == "release":
                album["track_sections"] = [] if state["unavailable"] else sections
                album["discogs_sections_unavailable"] = state["unavailable"]
        return result

    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: outcome(context))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    processor.process_next(worker_id="w")
    state["unavailable"] = True
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    processor.process_next(worker_id="w")
    with isolatedPostgres._connect(setup_url) as connection:
        assert _album_release_pages(connection, albums["cedar"])[0] == sections
        row = connection.execute(
            "select discogs_section_attempts, discogs_section_first_failed_at, discogs_section_retry_at"
            " from library.local_album_musicbrainz_releases where album_key = 'rel-cedar'").fetchone()
    assert (row["discogs_section_attempts"], row["discogs_section_first_failed_at"],
            row["discogs_section_retry_at"]) == (1, NOW, NOW + timedelta(hours=1))
    assert repository.claim_section_retry(now=NOW + timedelta(minutes=59)) is None
    due = repository.claim_section_retry(now=NOW + timedelta(hours=1))
    assert (due["release_mbid"], due["title"], due["first_failed_at"]) == (RELEASE, "Amber Cedar", NOW)
    # Held: a second lane does not take it again.
    assert repository.claim_section_retry(now=NOW + timedelta(hours=1)) is None
    repository.store_section_retry(row=due, track_sections=None, retry_at=NOW + timedelta(hours=2),
                                   observed_at=NOW + timedelta(hours=1))
    repository.store_section_retry(row=due, track_sections=[], retry_at=None, observed_at=NOW + timedelta(hours=2))
    with isolatedPostgres._connect(setup_url) as connection:
        row = connection.execute(
            "select discogs_section_attempts, discogs_section_retry_at, track_sections"
            " from library.local_album_musicbrainz_releases where album_key = 'rel-cedar'").fetchone()
    assert (row["discogs_section_attempts"], row["discogs_section_retry_at"], row["track_sections"]) == (0, None, [])


def test_the_matched_edition_stores_its_track_order_for_the_data_correction(monkeypatch):
    """The edition is the stored release; a reordered album keeps its
    pairing and the note, and S4 reads them back. A non-release decision stores none."""
    from music_app.services.musicbrainz_release_identity_postgres import album_track_pairing

    setup_url, repository, ids, _albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    pairing = [{"disc_number": 1, "track_number": 1, "release_disc": 1, "release_position": 2},
               {"disc_number": 1, "track_number": 2, "release_disc": 1, "release_position": 1}]

    def outcome(context):
        result = _outcome(context)
        for album in result["albums"]:
            album["edition"] = {"match_quality": "reordered", "track_pairing": pairing, "track_order_differs": True}
        return result

    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: outcome(context))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    processor.process_next(worker_id="w")
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums where album_key = 'rel-cedar'"
                                        ).fetchone()["library_id"]
        assert album_track_pairing(connection, library_id=library_id, album_key="rel-cedar") == {
            "release_mbid": RELEASE, "match_quality": "reordered", "track_order_differs": True,
            "pairing": {(1, 1): (1, 2), (1, 2): (1, 1)}}
        assert album_track_pairing(connection, library_id=library_id, album_key="rel-harbor") is None


def test_placeholder_tags_reach_the_resolver_filled_from_file_names_and_flagged_derived(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_artists where id = %s",
                                        (ids["amber"],)).fetchone()["library_id"]
        root = "C:\\fixture\\Root"
        root_id = connection.execute(
            "insert into library.library_roots (library_id, root_path, root_kind, is_active)"
            " values (%s, %s, 'main_library', true) returning id", (library_id, root)).fetchone()["id"]
        album_id = connection.execute(
            "insert into library.local_albums (library_id, artist_id, album_key, title, metadata)"
            " values (%s, %s, 'rel-untagged', '', '{}'::jsonb) returning id", (library_id, ids["amber"])).fetchone()["id"]
        for number, (title, name) in enumerate((("Track 01", "01 - Low Tide.mp3"),
                                                 ("02 - Quiet Room", "02 - Quiet Room.mp3")), start=1):
            track_id = connection.execute(
                "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
                " track_number, duration_seconds, metadata) values (%s, %s, %s, %s, %s, 1, %s, 200, '{}'::jsonb)"
                " returning id", (library_id, album_id, ids["amber"], f"rel-untagged-{number}", title, number)
            ).fetchone()["id"]
            connection.execute(
                "insert into library.local_track_files (track_id, library_root_id, private_path, metadata)"
                " values (%s, %s, %s, '{\"scan_cache\": {\"stale\": false}}'::jsonb)",
                (track_id, root_id, f"{root}\\Amberline\\1997 - Harbour Lights\\{name}"))
    seen = []
    from music_app.services import musicbrainz_release_identity as module
    monkeypatch.setattr(module, "resolve_album_releases",
                        lambda context, client: seen.append(context) or _outcome(context))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    assert processor.process_next(worker_id="w")["state"] == "succeeded"

    album = next(album for context in seen for album in context["albums"] if album["id"] == album_id)
    assert (album["title"], album["year"], album["derived"]) == ("Harbour Lights", 1997, ["title", "year"])
    assert [(track["title"], track["derived"]) for track in album["tracks"]] == [
        ("Low Tide", ["title"]), ("Quiet Room", ["title"])]
    # Albums with real tags reach the resolver unchanged.
    cedar = next(album for context in seen for album in context["albums"] if album["title"] == "Amber Cedar")
    assert cedar["derived"] == [] and all(track["derived"] == [] for track in cedar["tracks"])
    with isolatedPostgres._connect(setup_url) as connection:
        stored = connection.execute("select state, parsed_album, updated_at from library.local_album_filename_evidence"
                                    " where album_key = 'rel-untagged'").fetchone()
    assert (stored["state"], stored["parsed_album"]) == ("parsed", "Harbour Lights")

    # A second job with unchanged names rewrites nothing.
    repository.enqueue(reason="test", observed_at=NOW + timedelta(minutes=1), local_artist_id=ids["amber"], force=True)
    processor.process_next(worker_id="w")
    with isolatedPostgres._connect(setup_url) as connection:
        assert connection.execute("select updated_at from library.local_album_filename_evidence"
                                  " where album_key = 'rel-untagged'").fetchone()["updated_at"] == stored["updated_at"]


def test_an_albums_leftover_song_sets_are_stored_with_its_decision_and_cleared_by_an_empty_list(monkeypatch):
    """LOCAL EXTRAS: record() writes each album's leftover sets in the album row's transaction; an
    album outcome without the list leaves its stored sets alone, an empty list clears them."""
    from music_app.services.album_local_extras import album_leftovers

    setup_url, repository, ids, albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums where id = %s",
                                        (albums["cedar"],)).fetchone()["library_id"]
        track_ids = [row["id"] for row in connection.execute(
            "select id from library.local_tracks where album_id = %s order by id", (albums["cedar"],))]
    state = {"leftovers": [{"folder": "Amber Cedar/Bonus", "outcome": "none", "track_ids": track_ids[1:],
                            "signals": [], "diagnostic": None, "observed_at": NOW}]}

    def outcome(context):
        result = _outcome(context)
        for album in result["albums"]:
            if album["state"] == "release" and state["leftovers"] is not None:
                album["leftovers"] = state["leftovers"]
        return result

    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: outcome(context))
    clock = {"now": NOW}
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(),
                                                 now=lambda: clock["now"])

    def run():
        repository.enqueue(reason="test", observed_at=clock["now"], local_artist_id=ids["amber"], force=True)
        processor.process_next(worker_id="w")
        clock["now"] += timedelta(minutes=1)
        with isolatedPostgres._connect(setup_url) as connection:
            return {key: [(row["folder"], row["outcome"], row["track_ids"]) for row in rows]
                    for key, rows in album_leftovers(connection, library_id, ["rel-cedar", "rel-harbor"]).items()}

    assert run() == {"rel-cedar": [("Amber Cedar/Bonus", "none", track_ids[1:])]}
    state["leftovers"] = None  # not computed this time: the stored sets stay
    assert run() == {"rel-cedar": [("Amber Cedar/Bonus", "none", track_ids[1:])]}
    state["leftovers"] = []
    assert run() == {}


def test_each_track_reaches_the_matcher_with_its_folder_under_the_library_root_and_never_its_path(monkeypatch):
    from psycopg.types.json import Jsonb

    setup_url, repository, ids, albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums where id = %s",
                                        (albums["cedar"],)).fetchone()["library_id"]
        root_id = connection.execute(
            "insert into library.library_roots (library_id, root_path, root_kind, is_active)"
            " values (%s, '/music-root/', 'main_library', true) returning id", (library_id,)).fetchone()["id"]
        for track_key, path in (("rel-cedar-1", "/music-root/Amber/Cedar/01.flac"),
                                ("rel-cedar-2", "/music-root/Amber/Cedar/Bonus/02.flac"),
                                ("rel-harbor-1", "/music-root/03.flac")):
            connection.execute(
                "insert into library.local_track_files (track_id, library_root_id, private_path, metadata)"
                " select id, %s, %s, %s from library.local_tracks where track_key = %s",
                (root_id, path, Jsonb({"scan_cache": {"stale": False}}), track_key))
    seen = {}

    def outcome(context):
        for album in context["albums"]:
            for track in album["tracks"]:
                seen[(album["title"], track["track_number"])] = track
        return _outcome(context)

    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: outcome(context))
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(),
                                     now=lambda: NOW).process_next(worker_id="w")

    assert {key: track.get("folder") for key, track in seen.items()} == {
        ("Amber Cedar", 1): "Amber/Cedar", ("Amber Cedar", 2): "Amber/Cedar/Bonus",
        ("Harbor Field", 1): ".", ("Harbor Field", 2): None}
    assert not any("music-root" in str(track) for track in seen.values())


def _music_root(connection, library_id):
    return connection.execute(
        "insert into library.library_roots (library_id, root_path, root_kind, is_active)"
        " values (%s, '/music-root/', 'main_library', true) returning id", (library_id,)).fetchone()["id"]


def _add_file(connection, root_id, track_key, path, *, stale=False):
    from psycopg.types.json import Jsonb

    connection.execute(
        "insert into library.local_track_files (track_id, library_root_id, private_path, metadata)"
        " select id, %s, %s, %s from library.local_tracks where track_key = %s",
        (root_id, path, Jsonb({"scan_cache": {"stale": stale}}), track_key))


def _process_amber(monkeypatch, repository, ids, seen):
    from music_app.services import musicbrainz_release_identity as module

    def outcome(context):
        for album in context["albums"]:
            seen.setdefault(album["title"], []).extend(track["track_number"] for track in album["tracks"])
        return _outcome(context)

    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: outcome(context))
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(),
                                     now=lambda: NOW).process_next(worker_id="w")


def test_an_album_whose_files_are_all_gone_is_not_matched_and_keeps_its_stored_decision(monkeypatch):
    setup_url, repository, ids, albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums where id = %s",
                                        (albums["cedar"],)).fetchone()["library_id"]
        root_id = _music_root(connection, library_id)
        for track_key in ("rel-cedar-1", "rel-cedar-2", "rel-harbor-1", "rel-harbor-2"):
            _add_file(connection, root_id, track_key, f"/music-root/{track_key}.flac")
    _process_amber(monkeypatch, repository, ids, {})
    assert _rows(setup_url)["rel-harbor"]["diagnostic"] == "tracks_differ"

    # Harbor Field's files leave the library: their rows stay, marked stale.
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "update library.local_track_files set metadata = jsonb_set(metadata, '{scan_cache,stale}', 'true')"
            " where private_path like '/music-root/rel-harbor-%'")
    seen = {}
    _process_amber(monkeypatch, repository, ids, seen)

    assert seen == {"Amber Cedar": [1, 2]}
    harbor = _rows(setup_url)["rel-harbor"]
    assert (harbor["state"], harbor["diagnostic"]) == ("unresolved", "tracks_differ")


def test_an_album_image_split_by_its_cue_sheet_is_never_compared_as_one_track(monkeypatch):
    setup_url, repository, ids, albums = _seed(monkeypatch)
    sha = "a" * 64
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums where id = %s",
                                        (albums["cedar"],)).fetchone()["library_id"]
        root_id = _music_root(connection, library_id)
        _add_file(connection, root_id, "rel-cedar-1", "/music-root/Cedar/01.flac")
        # Track 2's file is a whole-album image; the sheet beside it plays it as track 3.
        _add_file(connection, root_id, "rel-cedar-2", "/music-root/Cedar/image.flac")
        connection.execute(
            "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
            " track_number, duration_seconds, metadata)"
            " values (%s, %s, %s, 'rel-cedar-3', 'Song 3', 1, 3, 200, '{}'::jsonb)",
            (library_id, albums["cedar"], ids["amber"]))
        program_id = connection.execute(
            "insert into library.cue_programs (library_id, library_root_id, source_kind, source_identity,"
            " source_bytes, revision_sha256, is_valid, is_active)"
            " values (%s, %s, 'external', 'Cedar/image.cue', 'x'::bytea, %s, true, true) returning id",
            (library_id, root_id, sha)).fetchone()["id"]
        media_id = connection.execute(
            "insert into library.cue_media_sources (library_id, library_root_id, private_path)"
            " values (%s, %s, '/music-root/Cedar/image.flac') returning id", (library_id, root_id)).fetchone()["id"]
        connection.execute(
            "insert into library.cue_track_segments (track_id, program_id, media_source_id, program_ordinal,"
            " start_frame, end_frame, source_revision_sha256)"
            " select id, %s, %s, 0, 0, 15000, %s from library.local_tracks where track_key = 'rel-cedar-3'",
            (program_id, media_id, sha))
    seen = {}
    _process_amber(monkeypatch, repository, ids, seen)

    assert sorted(seen["Amber Cedar"]) == [1, 3]


def test_an_edition_disc_sets_edition_is_stored_with_its_media_so_the_disc_shows_its_title(monkeypatch):
    """LOCAL EXTRAS: an edition_disc set names a disc of another edition; that edition's release is
    stored with its media, so Album Details reads "CD N • <medium title>" by key."""
    from music_app.services.album_local_extras import album_leftovers

    setup_url, repository, ids, albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    edition = "00000000-0000-4000-8000-00000000e2e2"
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums where id = %s",
                                        (albums["cedar"],)).fetchone()["library_id"]

    class Client:
        def get_json(self, *args, **kwargs):
            return None, {}

        def search_recordings(self, title, artists):
            return {"classification": "complete",
                    "recordings": [{"id": None, "title": title, "artist_mbids": artists, "release_mbids": [edition]}]}

        def lookup_release_tracklist(self, mbid):
            return {"classification": "complete", "release": {
                "id": edition, "title": "Amber Cedar (Deluxe)", "status": "Official", "release_group_id": GROUP,
                "artist_credit": [], "media": [
                    {"position": 1, "title": None, "tracks": []},
                    {"position": 2, "title": "Bonus Disc", "tracks": self.songs}]}}

    client = Client()

    def outcome(context):
        result = _outcome(context)
        cedar = next(album for album in context["albums"] if album["title"] == "Amber Cedar")
        for track in cedar["tracks"]:
            track["folder"] = "Amber Cedar/Bonus"
        client.songs = [{"position": n, "title": track["title"],
                         "length": int(track["duration_seconds"] * 1000) if track.get("duration_seconds") else None}
                        for n, track in enumerate(cedar["tracks"], start=1)]
        module._add_leftovers(context, context["albums"], result, client)
        return result

    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: outcome(context))
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(),
                                     now=lambda: NOW).process_next(worker_id="w")

    with isolatedPostgres._connect(setup_url) as connection:
        rows = album_leftovers(connection, library_id, ["rel-cedar"])["rel-cedar"]
        stored = connection.execute(
            "select release_group_mbid::text as group_mbid, media from integration.musicbrainz_releases"
            " where mbid = %s", (edition,)).fetchone()
    assert [(row["outcome"], str(row["release_mbid"]), row["disc_position"]) for row in rows] == [
        ("edition_disc", edition, 2)]
    assert stored["group_mbid"] == GROUP
    assert [(medium["position"], medium["title"]) for medium in stored["media"]] == [(1, None), (2, "Bonus Disc")]


def _album_flags(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        return sorted((row["album_key"], row["source"], row["reason"]) for row in connection.execute(
            "select album_key, source, reason from library.musicbrainz_contribution_flags where target_kind = 'album'"
        ).fetchall())


def _record_with_media(monkeypatch, repository, media):
    from music_app.services import musicbrainz_release_identity as module

    def outcome(context, client=None):
        result = _outcome(context)
        if RELEASE in result["releases"]:
            result["releases"][RELEASE]["media"] = media
        return result
    monkeypatch.setattr(module, "resolve_album_releases", outcome)
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    while processor.process_next(worker_id="w").get("processed", True):
        pass


def _medium(*lengths):
    return [{"position": 1, "title": "", "format": "CD", "track_count": len(lengths), "tracks": [
        {"position": number, "title": f"Remote {number}", "length": length}
        for number, length in enumerate(lengths, start=1)]}]


def test_one_albums_flags_of_two_writers_coexist_and_each_writer_clears_only_its_own(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums limit 1").fetchone()["library_id"]
        # Another writer's reasons (the Edits Queue's credit check) on both albums this run decides.
        for album_key in ("rel-cedar", "rel-else"):
            connection.execute(
                "insert into library.musicbrainz_contribution_flags (library_id, target_kind, album_key, source, reason)"
                " values (%s, 'album', %s, 'automatic', 'musicbrainz_credit_differs')", (library_id, album_key))
        # A stale "has no info" flag on the album that now resolves to a release.
        connection.execute(
            "insert into library.musicbrainz_contribution_flags (library_id, target_kind, album_key, source, reason)"
            " values (%s, 'album', 'rel-cedar', 'automatic', 'missing_from_musicbrainz')", (library_id,))
    repository.enqueue(reason="test", observed_at=NOW)

    _record_with_media(monkeypatch, repository, _medium(200000, 200000))

    assert _album_flags(setup_url) == [
        ("rel-cedar", "automatic", "musicbrainz_credit_differs"),
        ("rel-else", "automatic", "missing_from_musicbrainz"),
        ("rel-else", "automatic", "musicbrainz_credit_differs"),
    ]


def test_a_release_without_track_lengths_flags_its_album_until_musicbrainz_has_them(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    repository.enqueue(reason="test", observed_at=NOW)
    _record_with_media(monkeypatch, repository, _medium(200000, None))

    assert ("rel-cedar", "automatic", "musicbrainz_track_length_missing") in _album_flags(setup_url)
    from music_app.services import musicbrainz_problem_labels as labels
    with isolatedPostgres._connect(setup_url) as connection:
        library_id, album_id = (lambda row: (row["library_id"], row["id"]))(connection.execute(
            "select library_id, id from library.local_albums where album_key = 'rel-cedar'").fetchone())
        # The release matcher's own reason on the same album shows beside it.
        connection.execute(
            "insert into library.musicbrainz_contribution_flags (library_id, target_kind, album_key, source, reason)"
            " values (%s, 'album', 'rel-cedar', 'automatic', 'musicbrainz_no_matching_edition')", (library_id,))
        album = labels.read_album_labels(connection, library_id, [album_id])[album_id]
    item = labels.label_item({"problem_reasons": []}, album)
    assert item["problem_reasons"] == [labels.NO_MATCHING_EDITION_LABEL, labels.REMOTE_INFO_LABEL]
    remote = item["musicbrainz_remote_lengths"]
    assert (remote["field"], remote["missing"], remote["total"]) == ("track length", 1, 2)
    assert remote["rows"] == [{"disc_number": 1, "track_number": 2, "title_here": "Song 2", "length_here": 200,
                               "title_musicbrainz": "Remote 2"}]

    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    processor.queue_artist(ids["amber"])
    _record_with_media(monkeypatch, repository, _medium(200000, 201000))

    assert ("rel-cedar", "automatic", "musicbrainz_track_length_missing") not in _album_flags(setup_url)


def test_the_edits_queues_credit_and_part_number_flags_list_their_album_as_a_remote_info_update(monkeypatch):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_problem_labels as labels
    with isolatedPostgres._connect(setup_url) as connection:
        library_id, album_id = (lambda row: (row["library_id"], row["id"]))(connection.execute(
            "select library_id, id from library.local_albums where album_key = 'rel-else'").fetchone())
        # The Edits Queue writes one automatic album flag per reason (its 0413).
        for reason in ("credit_repeats_artist", "part_number_style"):
            connection.execute(
                "insert into library.musicbrainz_contribution_flags (library_id, target_kind, album_key, source, reason)"
                " values (%s, 'album', 'rel-else', 'automatic', %s)", (library_id, reason))
        album = labels.read_album_labels(connection, library_id, [album_id])[album_id]
        listed = {row["album_id"] for row in connection.execute(
            labels.LABELLED_ALBUM_IDS_SQL, {"library_id": library_id}).fetchall()}

    item = labels.label_item({"problem_reasons": []}, album)
    assert item["problem_reasons"] == [labels.REMOTE_INFO_LABEL], "one label for both reasons"
    assert "musicbrainz_remote_lengths" not in item, "no track-length rows without that reason"
    assert album_id in listed
