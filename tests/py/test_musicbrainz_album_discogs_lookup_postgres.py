"""Album Discogs lookups (0272) on real isolated PostgreSQL, rule by rule."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from music_app.services.musicbrainz_album_discogs_lookup_postgres import AlbumDiscogsLookupPostgresRepository
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_artist_migration_postgres import _dedicated_database_urls_or_skip

NOW = datetime(2026, 11, 22, 8, 0, tzinfo=timezone.utc)
BAND = "b5c6e1ad-4f5a-4b1a-9a1e-0123456789ab"
GROUP = "c5c6e1ad-4f5a-4b1a-9a1e-0123456789ab"
RELEASE = "d5c6e1ad-4f5a-4b1a-9a1e-0123456789ab"


@pytest.fixture
def seeded(monkeypatch):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
    artists, albums = {}, {}
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute(
            "select library.libraries.id from app.bootstrap_owners join library.libraries"
            " on library.libraries.owner_account_id = app.bootstrap_owners.account_id"
            " where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'").fetchone()["id"]
        connection.execute(
            "insert into integration.musicbrainz_artists (mbid, canonical_name, sort_name, artist_kind, refreshed_at)"
            " values (%s, 'Vela', 'Vela', 'Group', %s)", (BAND, NOW))
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, 'Album', %s)", (GROUP, NOW))
        connection.execute("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, refreshed_at)"
                           " values (%s, %s, 'Album', %s)", (RELEASE, GROUP, NOW))
        for key, state in (("matched", "matched"), ("unknown", "not_found"), ("other", "matched"),
                           ("unsure", "manual_review"), ("held", "manual_review")):
            artists[key] = connection.execute(
                "insert into library.local_artists (library_id, artist_key, name, metadata)"
                " values (%s, %s, %s, '{}'::jsonb) returning id",
                (library_id, f"dl-{key}", f"Vela {key}")).fetchone()["id"]
            connection.execute(
                "insert into library.local_artist_musicbrainz_matches (library_id, local_artist_id, state,"
                " artist_mbid, decision_source, confidence, evidence_summary, matcher_version, first_observed_at,"
                " last_observed_at, created_at, updated_at)"
                " values (%s, %s, %s, %s, %s, %s, 'x', 5, %s, %s, %s, %s)",
                (library_id, artists[key], state, BAND if state == "matched" else None,
                 "manual" if key == "held" else "automatic",
                 1 if state == "matched" else 0, NOW, NOW, NOW, NOW))
        for key, artist, diagnostic in (
            ("lacking", "matched", "no_title_match"), ("waiting", "matched", "budget_exhausted"),
            ("undecided", "matched", None), ("unknown", "unknown", "no_title_match"),
            ("elsewhere", "other", "no_title_match"), ("differing", "matched", "tracks_differ"),
            ("unsure-lacking", "unsure", "title_only"), ("held-lacking", "held", "no_title_match"),
        ):
            albums[key] = connection.execute(
                "insert into library.local_albums (library_id, artist_id, album_key, title, metadata)"
                " values (%s, %s, %s, %s, '{}'::jsonb) returning id",
                (library_id, artists[artist], f"dl-{key}", f"Album {key}")).fetchone()["id"]
            connection.execute(
                "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, track_number,"
                " duration_seconds, metadata) values (%s, %s, %s, %s, 'Opening', 1, 200, '{}'::jsonb)",
                (library_id, albums[key], artists[artist], f"dl-{key}-1"))
            if diagnostic:
                connection.execute(
                    "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, diagnostic,"
                    " matcher_version, observed_at) values (%s, %s, 'unresolved', %s, 1, %s)",
                    (library_id, f"dl-{key}", diagnostic, NOW))
        # Decided albums: a release credited to another artist, an agreeing one, a library owner's choice,
        # and a release decided for an artist MusicBrainz is unsure of.
        for key, artist, signals, source in (
            ("credited", "matched", ["artist_differs", "track_list"], "automatic"),
            ("agreed", "matched", ["track_list"], "automatic"),
            ("chosen", "matched", ["artist_differs"], "manual"),
            ("unsure", "unsure", ["track_list"], "automatic"),
            ("held", "held", ["track_list"], "automatic"),
        ):
            albums[key] = connection.execute(
                "insert into library.local_albums (library_id, artist_id, album_key, title, metadata)"
                " values (%s, %s, %s, %s, '{}'::jsonb) returning id",
                (library_id, artists[artist], f"dl-{key}", f"Album {key}")).fetchone()["id"]
            connection.execute(
                "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, track_number,"
                " duration_seconds, metadata) values (%s, %s, %s, %s, 'Opening', 1, 200, '{}'::jsonb)",
                (library_id, albums[key], artists[artist], f"dl-{key}-1"))
            connection.execute(
                "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
                " release_mbid, signals, decision_source, matcher_version, observed_at)"
                " values (%s, %s, 'release', %s, %s, %s, %s, 5, %s)",
                (library_id, f"dl-{key}", GROUP, RELEASE, signals, source, NOW))
        connection.commit()
    repository = AlbumDiscogsLookupPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    return setup_url, repository, artists, albums


def _queue_and_load(repository, artist_id, now=NOW):
    if not repository.enqueue(local_artist_id=artist_id, reason="test", observed_at=now):
        return None, []
    job = repository.claim_due_job(worker_id="worker", now=now, lease_duration=timedelta(minutes=10))
    return job, repository.load_albums(job_id=job["id"], worker_id="worker", limit=20, observed_at=now)


def _answer(repository, artist_id, found=None):
    job, albums = _queue_and_load(repository, artist_id)
    repository.record(job_id=job["id"], worker_id="worker", album=albums[0], found=found, observed_at=NOW)
    repository.finish(job_id=job["id"], worker_id="worker", state="succeeded", classification="complete",
                      observed_at=NOW)


def test_only_this_artists_albums_musicbrainz_lacks_are_asked(seeded):
    _url, repository, artists, albums = seeded
    _job, due = _queue_and_load(repository, artists["matched"])
    assert [(album["id"], album["reason"]) for album in due] == [
        (albums["lacking"], "no_title_match"), (albums["differing"], "musicbrainz_unresolved"),
        (albums["credited"], "credit_disagrees")]
    assert due[0]["canonical_name"] == "Vela"
    assert due[0]["tracks"][0]["title"] == "Opening"


def test_an_album_musicbrainz_gave_up_on_is_asked(seeded):
    url, repository, artists, albums = seeded
    with isolatedPostgres._connect(url) as connection:
        connection.execute("update library.local_album_musicbrainz_releases set signals = '{asked_first}'"
                           " where album_key = 'dl-waiting'")
    _job, due = _queue_and_load(repository, artists["matched"])
    assert (albums["waiting"], "musicbrainz_unresolved") in [(album["id"], album["reason"]) for album in due]


def test_an_album_whose_files_are_all_gone_is_never_asked(seeded):
    from psycopg.types.json import Jsonb

    url, repository, artists, albums = seeded
    with isolatedPostgres._connect(url) as connection:
        library_id = connection.execute("select library_id from library.local_albums where id = %s",
                                        (albums["lacking"],)).fetchone()["library_id"]
        root_id = connection.execute(
            "insert into library.library_roots (library_id, root_path, root_kind, is_active)"
            " values (%s, '/music-root/', 'main_library', true) returning id", (library_id,)).fetchone()["id"]
        connection.execute(
            "insert into library.local_track_files (track_id, library_root_id, private_path, metadata)"
            " select id, %s, '/music-root/gone.flac', %s from library.local_tracks where track_key = 'dl-lacking-1'",
            (root_id, Jsonb({"scan_cache": {"stale": True}})))
    _job, due = _queue_and_load(repository, artists["matched"])
    assert [album["id"] for album in due] == [albums["differing"], albums["credited"]]


def test_an_album_decided_only_to_a_release_group_is_asked_unless_the_owner_chose_it_and_a_copy_never(seeded):
    url, repository, artists, albums = seeded
    with isolatedPostgres._connect(url) as connection:
        library_id = connection.execute("select library_id from library.local_albums limit 1").fetchone()["library_id"]
        for key, source in (("grouped", "automatic"), ("grouped-chosen", "manual"), ("copy", "automatic")):
            albums[key] = connection.execute(
                "insert into library.local_albums (library_id, artist_id, album_key, title, metadata)"
                " values (%s, %s, %s, %s, '{}'::jsonb) returning id",
                (library_id, artists["matched"], f"dl-{key}", f"Album {key}")).fetchone()["id"]
            connection.execute(
                "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, track_number,"
                " duration_seconds, metadata) values (%s, %s, %s, %s, 'Opening', 1, 200, '{}'::jsonb)",
                (library_id, albums[key], artists["matched"], f"dl-{key}-1"))
            connection.execute(
                "insert into library.local_album_musicbrainz_releases (library_id, album_key, state,"
                " release_group_mbid, signals, decision_source, matcher_version, observed_at)"
                " values (%s, %s, 'release_group', %s, '{}', %s, 5, %s)",
                (library_id, f"dl-{key}", GROUP, source, NOW))
        # A copy of another local album's tracks decides nothing of its own and is never asked.
        connection.execute("update library.local_album_musicbrainz_releases set state = 'unresolved',"
                           " release_group_mbid = null, diagnostic = 'duplicate' where album_key = 'dl-copy'")
        connection.commit()
    _job, due = _queue_and_load(repository, artists["matched"])
    assert [(album["id"], album["reason"]) for album in due][-1] == (albums["grouped"], "musicbrainz_unresolved")
    assert not {albums["grouped-chosen"], albums["copy"]} & {album["id"] for album in due}


def test_an_artist_musicbrainz_did_not_find_waits_for_the_artist_fallbacks_answer(seeded):
    _url, repository, artists, _albums = seeded
    assert _queue_and_load(repository, artists["unknown"]) == (None, [])


def test_a_release_decided_for_an_artist_musicbrainz_is_unsure_of_is_cross_checked(seeded):
    _url, repository, artists, albums = seeded
    _job, due = _queue_and_load(repository, artists["unsure"])
    assert [(album["id"], album["reason"], album["canonical_name"]) for album in due] == [
        (albums["unsure-lacking"], "musicbrainz_unresolved", None), (albums["unsure"], "artist_unsure", None)]


def test_an_artist_the_owner_holds_for_review_is_never_cross_checked(seeded):
    _url, repository, artists, _albums = seeded
    assert _queue_and_load(repository, artists["held"]) == (None, [])


def test_an_answer_keeps_the_step_that_found_it_and_its_requests_and_an_answer_without_them_stays_unknown(seeded):
    url, repository, artists, _albums = seeded
    found = {"discogs_release_id": 600, "discogs_title": "Album lacking", "tracks": [], "barcodes": []}
    job, albums = _queue_and_load(repository, artists["matched"])
    repository.record(job_id=job["id"], worker_id="worker", album=albums[0], found=found, observed_at=NOW,
                      search_step="first_name", request_count=2)
    repository.record(job_id=job["id"], worker_id="worker", album=albums[1], found=None, observed_at=NOW,
                      search_step=None, request_count=13)
    repository.record(job_id=job["id"], worker_id="worker", album=albums[2], found=found, observed_at=NOW)
    with isolatedPostgres._connect(url) as connection:
        stored = connection.execute("select state, search_step, request_count from library.local_album_discogs_lookups"
                                    " order by request_count nulls last").fetchall()
    assert [(row["state"], row["search_step"], row["request_count"]) for row in stored] == [
        ("found", "first_name", 2), ("not_found", None, 13), ("found", None, None)]


def test_an_answer_rests_thirty_days(seeded):
    _url, repository, artists, albums = seeded
    _answer(repository, artists["matched"])
    job, due = _queue_and_load(repository, artists["matched"], NOW + timedelta(days=29))
    assert [album["id"] for album in due] == [albums["differing"], albums["credited"]]
    repository.finish(job_id=job["id"], worker_id="worker", state="succeeded", classification="complete",
                      observed_at=NOW + timedelta(days=29))
    assert len(_queue_and_load(repository, artists["matched"], NOW + timedelta(days=31))[1]) == 3


def test_a_retagged_album_is_waiting_again(seeded):
    url, repository, artists, albums = seeded
    _answer(repository, artists["matched"])
    with isolatedPostgres._connect(url) as connection:
        connection.execute("update library.local_albums set title = 'Album retagged' where id = %s",
                           (albums["lacking"],))
        connection.commit()
    assert albums["lacking"] in [album["id"] for album in _queue_and_load(repository, artists["matched"])[1]]


def test_a_found_release_is_stored_with_the_answer(seeded):
    url, repository, artists, _albums = seeded
    _answer(repository, artists["matched"], found={
        "discogs_release_id": 600, "discogs_title": "Album lacking", "tracks": [], "barcodes": [],
        "artists": [{"id": 42, "name": "Vela", "anv": None, "join": ""}]})
    with isolatedPostgres._connect(url) as connection:
        stored = connection.execute(
            "select state, discogs_release_id, reason from library.local_album_discogs_lookups").fetchall()
        credits = connection.execute("select artists from integration.discogs_releases where id = 600").fetchone()
    assert [(row["state"], row["discogs_release_id"], row["reason"]) for row in stored] == [
        ("found", 600, "no_title_match")]
    assert credits["artists"] == [{"id": 42, "name": "Vela", "anv": None, "join": ""}]


def test_a_cross_checked_album_keeps_why_it_was_asked(seeded):
    url, repository, artists, _albums = seeded
    _answer(repository, artists["unsure"])
    with isolatedPostgres._connect(url) as connection:
        stored = connection.execute("select state, reason from library.local_album_discogs_lookups").fetchall()
    assert [(row["state"], row["reason"]) for row in stored] == [("not_found", "musicbrainz_unresolved")]

def test_an_artist_with_an_unresolved_cyrillic_title_naming_a_number_is_compared_again_once(seeded):
    from pathlib import Path

    url, _repository, _artists, _albums = seeded
    [migration] = Path(__file__).resolve().parents[2].glob("migrations/postgres/*_compare_cyrillic_number_titles_again.sql")
    with isolatedPostgres._connect(url) as connection:
        library_id = connection.execute("select library_id from library.local_albums limit 1").fetchone()["library_id"]
        named = {}
        for key, title in (("numbered", "Двадцать зим"), ("digits", "20 зим"), ("plain", "Тихий свет"),
                           ("latin", "Twenty Winters")):
            named[key] = connection.execute(
                "insert into library.local_artists (library_id, artist_key, name, metadata)"
                " values (%s, %s, %s, '{}'::jsonb) returning id", (library_id, f"cy-{key}", f"Cy {key}")).fetchone()["id"]
            connection.execute(
                "insert into library.local_albums (library_id, artist_id, album_key, title, metadata)"
                " values (%s, %s, %s, %s, '{}'::jsonb)", (library_id, named[key], f"cy-{key}", title))
            connection.execute(
                "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, diagnostic,"
                " matcher_version, observed_at) values (%s, %s, 'unresolved', 'tracks_differ', 6, %s)",
                (library_id, f"cy-{key}", NOW))
        connection.commit()
        for _run in range(2):
            connection.execute(migration.read_text(encoding="utf-8"))
            connection.commit()
        queued = connection.execute(
            "select local_artist_id from ops.metadata_enrichment_jobs where reason = 'cyrillic_number_words'"
            " order by local_artist_id").fetchall()
    assert [row["local_artist_id"] for row in queued] == sorted([named["numbered"], named["digits"]])


_FOUND = {
    "discogs_release_id": 600, "discogs_title": "Album lacking", "discogs_year": "2010", "barcodes": [],
    "artists": [{"id": 42, "name": "Vela", "anv": None, "join": ""}],
    "extraartists": [{"id": 77, "name": "Ann Writer", "anv": None, "role": "Written-By", "tracks": None}],
    "tracks": [{"position": "A1", "disc": 1, "title": "Opening", "length": 200000, "artists": [], "section": None,
                "extraartists": [{"id": 79, "name": "Cy Composer", "anv": None, "role": "Music By"}]}],
    "genres": ["Rock"], "styles": ["Art Rock"], "labels": [{"id": 31, "name": "Quiet Label", "catno": "QL 001"}],
    "country": "Germany", "formats": [{"name": "CD", "qty": 1, "descriptions": ["Album"], "text": None}],
    "released": "2010-03", "disc_position": None, "signals": ["track_count", "track_list"],
    "file_runs": [{"local_track_id": 1, "release_disc": 1, "release_position": 1, "count": 2}],
    "match_quality": "order_exact", "track_pairing": [
        {"disc_number": 1, "track_number": 1, "release_disc": 1, "release_position": 1, "position": "A1"}],
}


def test_a_found_release_is_stored_whole_with_how_the_tracks_pair(seeded):
    url, repository, artists, _albums = seeded
    _answer(repository, artists["matched"], found=_FOUND)
    with isolatedPostgres._connect(url) as connection:
        stored = connection.execute(
            "select disc_position, signals, match_quality, track_pairing, file_runs from library.local_album_discogs_lookups"
        ).fetchone()
        release = connection.execute(
            "select release_year, extraartists, tracks, genres, styles, labels, country, formats, released,"
            " details_version from integration.discogs_releases where id = 600").fetchone()
    assert (stored["disc_position"], stored["signals"], stored["match_quality"]) == (
        None, ["track_count", "track_list"], "order_exact")
    assert (stored["track_pairing"], stored["file_runs"]) == (_FOUND["track_pairing"], _FOUND["file_runs"])
    assert release["extraartists"] == _FOUND["extraartists"]
    assert release["tracks"][0]["extraartists"] == _FOUND["tracks"][0]["extraartists"]
    assert (release["release_year"], release["genres"], release["styles"], release["country"], release["released"]) == (
        "2010", ["Rock"], ["Art Rock"], "Germany", "2010-03")
    assert release["labels"] == _FOUND["labels"] and release["formats"] == _FOUND["formats"]
    assert release["details_version"] == 2


def test_a_not_found_answer_has_no_pairing(seeded):
    url, _repository, artists, albums = seeded
    with isolatedPostgres._connect(url) as connection, pytest.raises(Exception, match="pairing"):
        connection.execute(
            "insert into library.local_album_discogs_lookups (library_id, album_key, state, searched_signature,"
            " observed_at, match_quality) select library_id, album_key, 'not_found', 'x', now(), 'order_exact'"
            " from library.local_albums where id = %s", (albums["lacking"],))


def _store_found_before_details(url, repository, artists):
    """A release found before 0405: its row has no details and its answer no pairing."""
    _answer(repository, artists["matched"], found=_FOUND)
    with isolatedPostgres._connect(url) as connection:
        connection.execute("update integration.discogs_releases set details_version = 0")
        connection.execute("update library.local_album_discogs_lookups set disc_position = null, signals = '{}',"
                           " match_quality = null, track_pairing = '[]'")
        connection.commit()


def test_a_release_found_before_its_details_were_kept_is_asked_again_by_its_id(seeded):
    url, repository, artists, albums = seeded
    _store_found_before_details(url, repository, artists)
    _job, due = _queue_and_load(repository, artists["matched"])
    refreshed = [album for album in due if album["id"] == albums["lacking"]]
    assert [album["known_release_id"] for album in refreshed] == [600]
    assert all(album.get("known_release_id") is None for album in due if album["id"] != albums["lacking"])


def test_a_found_release_with_its_details_is_not_asked_again(seeded):
    _url, repository, artists, albums = seeded
    _answer(repository, artists["matched"], found=_FOUND)
    _job, due = _queue_and_load(repository, artists["matched"])
    assert albums["lacking"] not in [album["id"] for album in due]


def test_releases_found_before_their_details_are_marked_once_for_the_existing_job(seeded):
    from pathlib import Path

    url, repository, artists, _albums = seeded
    _store_found_before_details(url, repository, artists)
    [migration] = Path(__file__).resolve().parents[2].glob("migrations/postgres/0405_*.sql")
    with isolatedPostgres._connect(url) as connection:
        for _run in range(2):
            connection.execute(migration.read_text(encoding="utf-8"))
            connection.commit()
        marked = connection.execute(
            "select local_artist_id, state from ops.metadata_enrichment_jobs"
            " where job_kind = 'album_discogs_lookup' and reason = 'discogs_release_details'").fetchall()
    assert [(row["local_artist_id"], row["state"]) for row in marked] == [(artists["matched"], "queued")]


def _artistless(url, key, *, decided, album_artist="Various Artists"):
    with isolatedPostgres._connect(url) as connection:
        library_id = connection.execute("select library_id from library.local_albums limit 1").fetchone()["library_id"]
        album_id = connection.execute(
            "insert into library.local_albums (library_id, artist_id, album_key, title, metadata)"
            " values (%s, null, %s, %s, %s::jsonb) returning id",
            (library_id, f"va-{key}", f"Sampler {key}",
             json.dumps({"album_artist": album_artist} if album_artist else {}))).fetchone()["id"]
        for number, title in ((1, "Opening"), (2, "Closing")):
            connection.execute(
                "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, track_number,"
                " duration_seconds, metadata) values (%s, %s, null, %s, %s, %s, 200, '{}'::jsonb)",
                (library_id, album_id, f"va-{key}-{number}", title, number))
        if decided:
            connection.execute(
                "insert into library.local_album_musicbrainz_releases (library_id, album_key, state,"
                " release_group_mbid, release_mbid, signals, decision_source, matcher_version, observed_at)"
                " values (%s, %s, 'release', %s, %s, '{track_list}', 'automatic', 6, %s)",
                (library_id, f"va-{key}", GROUP, RELEASE, NOW))
        else:
            connection.execute(
                "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, diagnostic,"
                " matcher_version, observed_at) values (%s, %s, 'unresolved', 'no_title_match', 6, %s)",
                (library_id, f"va-{key}", NOW))
        connection.commit()
    return album_id


def test_an_album_without_an_artist_musicbrainz_left_unresolved_is_asked_by_its_own_job(seeded):
    url, repository, _artists, _albums = seeded
    album_id = _artistless(url, "lacking", decided=False)
    assert repository.enqueue(local_album_id=album_id, reason="test", observed_at=NOW) == 1
    assert repository.enqueue(local_album_id=album_id, reason="test", observed_at=NOW) == 0
    job = repository.claim_due_job(worker_id="worker", now=NOW, lease_duration=timedelta(minutes=10))
    assert (job["target_kind"], job["local_album_id"], job["local_artist_id"]) == ("album", album_id, None)
    [album] = repository.load_albums(job_id=job["id"], worker_id="worker", limit=20, observed_at=NOW)
    assert (album["id"], album["local_name"], album["reason"]) == (album_id, "Various Artists",
                                                                   "musicbrainz_unresolved")
    assert [track["title"] for track in album["tracks"]] == ["Opening", "Closing"]
    repository.record(job_id=job["id"], worker_id="worker", album=album, found=_FOUND, observed_at=NOW)
    with isolatedPostgres._connect(url) as connection:
        stored = connection.execute(
            "select lookups.state, lookups.match_quality from library.local_album_discogs_lookups lookups"
            " join library.local_albums albums using (library_id, album_key) where albums.id = %s",
            (album_id,)).fetchall()
    assert [(row["state"], row["match_quality"]) for row in stored] == [("found", "order_exact")]


def test_an_album_without_an_artist_musicbrainz_decided_is_not_asked(seeded):
    url, repository, _artists, _albums = seeded
    album_id = _artistless(url, "decided", decided=True)
    assert repository.enqueue(local_album_id=album_id, reason="test", observed_at=NOW) == 0


def test_an_artist_job_never_reaches_an_album_without_an_artist(seeded):
    url, repository, artists, _albums = seeded
    album_id = _artistless(url, "apart", decided=False)
    _job, due = _queue_and_load(repository, artists["matched"])
    assert album_id not in [album["id"] for album in due]


def test_an_album_without_an_artist_or_an_album_artist_tag_is_never_asked(seeded):
    url, repository, _artists, _albums = seeded
    album_id = _artistless(url, "nameless", decided=False, album_artist=None)
    assert repository.enqueue(local_album_id=album_id, reason="test", observed_at=NOW) == 0


def test_one_reader_gives_a_lookups_discogs_match_in_the_shared_shape(seeded):
    from music_app.services.discogs_album_matches_postgres import load_discogs_album_matches

    url, repository, artists, _albums = seeded
    _answer(repository, artists["matched"], found=_FOUND)
    with isolatedPostgres._connect(url) as connection:
        library_id = connection.execute("select library_id from library.local_albums limit 1").fetchone()["library_id"]
        matches = load_discogs_album_matches(connection, library_id=library_id, album_keys=["dl-lacking", "dl-agreed"])
    assert list(matches) == ["dl-lacking"]
    match = matches["dl-lacking"]
    assert (match["source"], match["discogs_release_id"], match["match_quality"], match["signals"]) == (
        "lookup", 600, "order_exact", ["track_count", "track_list"])
    assert match["release"]["extraartists"] == _FOUND["extraartists"] and match["release"]["released"] == "2010-03"


def _reorder(url, key):
    with isolatedPostgres._connect(url) as connection:
        connection.execute(
            "update library.local_album_musicbrainz_releases set match_quality = 'reordered', track_order_differs = true,"
            " track_pairing = '[{\"disc_number\": 1, \"track_number\": 1, \"release_disc\": 1, \"release_position\": 2}]'"
            " where album_key = %s", (key,))
        connection.execute(
            "insert into library.local_album_musicbrainz_proposals (library_id, album_key, field, disc_number,"
            " track_number, current_value, proposed_value, kind, observed_at)"
            " select library_id, album_key, 'track_number', 1, 1, '1', '2', 'track_order', %s"
            " from library.local_albums where album_key = %s", (NOW, key))
        connection.commit()


def test_an_album_in_no_musicbrainz_editions_order_is_asked_for_its_discogs_order_once(seeded):
    url, repository, artists, albums = seeded
    _reorder(url, "dl-agreed")
    job, due = _queue_and_load(repository, artists["matched"])
    asked = {album["id"]: (album["reason"], album["order_differs"]) for album in due}
    assert asked[albums["agreed"]] == ("order_differs", True)
    assert asked[albums["lacking"]] == ("no_title_match", False)
    [agreed] = [album for album in due if album["id"] == albums["agreed"]]
    # A Discogs version in the files' order: the order source; the MusicBrainz release stays, and
    # no reorder is proposed.
    repository.record(job_id=job["id"], worker_id="worker", album=agreed,
                      found={**_FOUND, "order_release_id": 702}, observed_at=NOW)
    repository.finish(job_id=job["id"], worker_id="worker", state="succeeded", classification="complete",
                      observed_at=NOW)
    with isolatedPostgres._connect(url) as connection:
        stored = connection.execute("select order_release_id, order_checked from library.local_album_discogs_lookups"
                                    " where album_key = 'dl-agreed'").fetchone()
        assert (stored["order_release_id"], stored["order_checked"]) == (702, True)
        assert connection.execute("select count(*) as n from library.local_album_musicbrainz_proposals"
                                  " where album_key = 'dl-agreed' and kind = 'track_order'").fetchone()["n"] == 0
        assert connection.execute("select release_mbid::text from library.local_album_musicbrainz_releases"
                                  " where album_key = 'dl-agreed'").fetchone()["release_mbid"] == RELEASE
    _job, due = _queue_and_load(repository, artists["matched"])
    assert albums["agreed"] not in {album["id"] for album in due}


def test_an_album_whose_discogs_order_was_checked_and_not_found_is_not_asked_again(seeded):
    url, repository, artists, albums = seeded
    _reorder(url, "dl-agreed")
    job, due = _queue_and_load(repository, artists["matched"])
    [agreed] = [album for album in due if album["id"] == albums["agreed"]]
    repository.record(job_id=job["id"], worker_id="worker", album=agreed, found=None, observed_at=NOW)
    repository.finish(job_id=job["id"], worker_id="worker", state="succeeded", classification="complete",
                      observed_at=NOW)
    with isolatedPostgres._connect(url) as connection:
        assert connection.execute("select count(*) as n from library.local_album_musicbrainz_proposals"
                                  " where album_key = 'dl-agreed'").fetchone()["n"] == 1, "no order source: kept"
    _job, due = _queue_and_load(repository, artists["matched"])
    assert albums["agreed"] not in {album["id"] for album in due}


def _discogs_identity(url, artist_id, *, found=True, stored_album_id=None):
    """The artist fallback's answer for an artist MusicBrainz did not find, and the album it kept a release for."""
    with isolatedPostgres._connect(url) as connection:
        connection.execute("insert into integration.discogs_artists (id, name, refreshed_at) values (41, 'Vela', %s)"
                           " on conflict do nothing", (NOW,))
        connection.execute(
            "insert into library.local_artist_discogs_identities (library_id, local_artist_id, state, discogs_artist_id,"
            " observed_at) select library_id, id, %s, %s, %s from library.local_artists where id = %s",
            ("found" if found else "not_found", 41 if found else None, NOW, artist_id))
        if stored_album_id:
            connection.execute("insert into integration.discogs_releases (id, title, refreshed_at)"
                               " values (42, 'Album', %s) on conflict do nothing", (NOW,))
            connection.execute(
                "insert into library.local_album_discogs_releases (library_id, album_key, discogs_release_id, observed_at)"
                " select library_id, album_key, 42, %s from library.local_albums where id = %s", (NOW, stored_album_id))
        connection.commit()


def test_an_artist_only_discogs_identified_has_each_album_its_fallback_kept_no_release_for_asked(seeded):
    url, repository, artists, albums = seeded
    _discogs_identity(url, artists["unknown"])
    _job, due = _queue_and_load(repository, artists["unknown"])
    assert [(album["id"], album["reason"]) for album in due] == [(albums["unknown"], "discogs_artist_only")]


def test_an_album_the_artist_fallback_kept_a_release_for_or_an_artist_discogs_lacks_too_is_not_asked(seeded):
    url, repository, artists, albums = seeded
    _discogs_identity(url, artists["unknown"], stored_album_id=albums["unknown"])
    assert _queue_and_load(repository, artists["unknown"]) == (None, [])


def test_an_artist_neither_musicbrainz_nor_discogs_found_has_each_album_asked_once_until_it_or_the_search_changes(seeded):
    url, repository, artists, albums = seeded
    _discogs_identity(url, artists["unknown"], found=False)
    job, due = _queue_and_load(repository, artists["unknown"])
    assert [(album["id"], album["reason"]) for album in due] == [(albums["unknown"], "no_artist_found")]
    repository.record(job_id=job["id"], worker_id="worker", album=due[0], found=None, observed_at=NOW)
    repository.finish(job_id=job["id"], worker_id="worker", state="succeeded", classification="complete",
                      observed_at=NOW)
    # Its not-found answer stands: no rest period asks it again.
    assert _queue_and_load(repository, artists["unknown"], now=NOW + timedelta(days=90)) == (None, [])
    # An answer of an earlier search is asked again, once.
    with isolatedPostgres._connect(url) as connection:
        connection.execute("update library.local_album_discogs_lookups set search_version = 1")
        connection.commit()
    job, due = _queue_and_load(repository, artists["unknown"], now=NOW + timedelta(days=90))
    assert [album["id"] for album in due] == [albums["unknown"]]
    repository.record(job_id=job["id"], worker_id="worker", album=due[0], found=None, observed_at=NOW + timedelta(days=90))
    repository.finish(job_id=job["id"], worker_id="worker", state="succeeded", classification="complete",
                      observed_at=NOW + timedelta(days=90))
    assert _queue_and_load(repository, artists["unknown"], now=NOW + timedelta(days=90)) == (None, [])
    # A retagged album is asked again.
    with isolatedPostgres._connect(url) as connection:
        connection.execute("update library.local_tracks set title = 'Opening (retagged)' where album_id = %s",
                           (albums["unknown"],))
        connection.commit()
    _job, due = _queue_and_load(repository, artists["unknown"], now=NOW + timedelta(days=90))
    assert [album["id"] for album in due] == [albums["unknown"]]


def test_the_one_time_backfill_queues_each_discogs_only_artist_once_and_is_idempotent(seeded):
    from pathlib import Path

    url, _repository, artists, _albums = seeded
    _discogs_identity(url, artists["unknown"])
    backfill = (Path(__file__).resolve().parents[2] / "migrations" / "postgres"
                / "0419_ask_discogs_about_discogs_only_artists_albums.sql").read_text(encoding="utf-8")
    with isolatedPostgres._connect(url) as connection:
        connection.execute("delete from ops.metadata_enrichment_jobs where job_kind = 'album_discogs_lookup'")
        connection.execute(backfill)
        connection.execute(backfill)
        rows = connection.execute(
            "select local_artist_id, state, reason from ops.metadata_enrichment_jobs"
            " where job_kind = 'album_discogs_lookup'").fetchall()
    assert [(row["local_artist_id"], row["state"], row["reason"]) for row in rows] == [
        (artists["unknown"], "queued", "discogs_artist_only_backfill")]


def test_album_details_link_the_discogs_release_a_lookup_found(seeded):
    """An album of a matched band that MusicBrainz lacks shows the release its lookup found, as an album
    of an artist MusicBrainz lacks shows its fallback's: the release page link under the art."""
    from music_app.services.library_browse_postgres import _album_release_pages

    url, repository, artists, _albums = seeded
    _answer(repository, artists["matched"], found=_FOUND)
    with isolatedPostgres._connect(url) as connection:
        album_id = connection.execute(
            "select id from library.local_albums where album_key = 'dl-lacking'").fetchone()["id"]
        _sections, links, _counts = _album_release_pages(connection, album_id)
    assert {"provider": "discogs", "url": "https://www.discogs.com/release/600"} in links


def test_one_order_names_the_fallbacks_release_before_a_lookups_everywhere(seeded):
    """An album both jobs matched: the shared reader, Album Details and the SQL the Edits Queue and the
    Gallery header's genres use all name the artist fallback's release, then the lookup's."""
    from music_app.services.discogs_album_matches_postgres import discogs_release_id_sql, load_discogs_album_matches
    from music_app.services.library_browse_postgres import _album_release_pages

    url, repository, artists, _albums = seeded
    _answer(repository, artists["matched"], found=_FOUND)
    with isolatedPostgres._connect(url) as connection:
        album = connection.execute(
            "select id, library_id from library.local_albums where album_key = 'dl-lacking'").fetchone()
        connection.execute("insert into integration.discogs_releases (id, title, refreshed_at)"
                           " values (601, 'Fixture Fallback Release', now())")
        connection.execute("insert into library.local_album_discogs_releases (library_id, album_key, discogs_release_id,"
                           " observed_at) values (%s, 'dl-lacking', 601, now())", (album["library_id"],))
        matches = load_discogs_album_matches(connection, library_id=album["library_id"], album_keys=["dl-lacking"])
        shared = connection.execute(f"select {discogs_release_id_sql('album')} as id from library.local_albums album"
                                    " where album.id = %s", (album["id"],)).fetchone()["id"]
        links = _album_release_pages(connection, album["id"])[1]
    assert (matches["dl-lacking"]["source"], matches["dl-lacking"]["discogs_release_id"]) == ("fallback", 601)
    assert shared == 601
    assert [link["url"] for link in links if link["provider"] == "discogs"] == ["https://www.discogs.com/release/601"]


def test_a_split_names_album_musicbrainz_left_unresolved_is_asked(seeded):
    # A name MusicBrainz splits over several artists (per_album), its album filed under none of them yet.
    url, repository, artists, albums = seeded
    with isolatedPostgres._connect(url) as connection:
        connection.execute("update library.local_artist_musicbrainz_matches set state = 'per_album', artist_mbid = null,"
                           " confidence = 0 where local_artist_id = %s", (artists["other"],))
        connection.commit()
    _job, due = _queue_and_load(repository, artists["other"])
    assert [(album["id"], album["reason"], album["canonical_name"]) for album in due] == [
        (albums["elsewhere"], "musicbrainz_unresolved", None)]


def test_a_collaborations_album_musicbrainz_left_unresolved_is_asked(seeded):
    # A name settled as a collaboration of several artists, no MusicBrainz artist standing for the album.
    url, repository, artists, albums = seeded
    with isolatedPostgres._connect(url) as connection:
        connection.execute("update library.local_artist_musicbrainz_matches set state = 'collaboration',"
                           " artist_mbid = null, confidence = 0 where local_artist_id = %s", (artists["other"],))
        connection.commit()
    _job, due = _queue_and_load(repository, artists["other"])
    assert [(album["id"], album["reason"], album["canonical_name"]) for album in due] == [
        (albums["elsewhere"], "musicbrainz_unresolved", None)]


def test_a_not_found_answer_of_an_earlier_search_is_asked_again_once_and_a_found_one_is_not(seeded):
    from music_app.services.musicbrainz_album_discogs_lookup_postgres import SEARCH_VERSION

    url, repository, artists, albums = seeded
    _answer(repository, artists["matched"])  # the first due album, "lacking", not found
    _answer(repository, artists["matched"], found=_FOUND)  # then "differing", found
    with isolatedPostgres._connect(url) as connection:
        assert {row["search_version"] for row in connection.execute(
            "select search_version from library.local_album_discogs_lookups").fetchall()} == {SEARCH_VERSION}
        connection.execute("update library.local_album_discogs_lookups set search_version = %s", (SEARCH_VERSION - 3,))
        connection.commit()
    job, due = _queue_and_load(repository, artists["matched"], NOW + timedelta(days=1))
    assert [album["id"] for album in due] == [albums["lacking"], albums["credited"]]
    repository.record(job_id=job["id"], worker_id="worker", album=due[0], found=None, observed_at=NOW + timedelta(days=1))
    repository.finish(job_id=job["id"], worker_id="worker", state="succeeded", classification="complete",
                      observed_at=NOW + timedelta(days=1))
    assert [album["id"] for album in _queue_and_load(repository, artists["matched"], NOW + timedelta(days=2))[1]] == [
        albums["credited"]]


def test_an_answer_only_the_part_rule_can_change_is_asked_again_for_a_title_naming_a_part_alone(seeded):
    url, repository, artists, albums = seeded
    _answer(repository, artists["matched"])  # "lacking", not found
    with isolatedPostgres._connect(url) as connection:
        connection.execute("update library.local_album_discogs_lookups set search_version = 4")
        connection.commit()
    assert repository.outdated_targets(after=(0, ""), limit=20) == ([], None)
    with isolatedPostgres._connect(url) as connection:
        connection.execute("update library.local_albums set title = 'Harbour Vol. 2' where id = %s", (albums["lacking"],))
        # The changed title alone is another reason to ask: this is about the search's version.
        connection.commit()
    assert repository.outdated_targets(after=(0, ""), limit=20) == ([{"local_artist_id": artists["matched"]}], None)


def test_an_answer_of_search_5_is_asked_again_only_where_the_sixth_can_change_it(seeded):
    url, repository, artists, albums = seeded
    _answer(repository, artists["matched"])  # "lacking", of one song, not found
    asked, nobody = ([{"local_artist_id": artists["matched"]}], None), ([], None)

    def change(sql):
        with isolatedPostgres._connect(url) as connection:
            connection.execute(sql, (albums["lacking"],))
            connection.commit()
        return repository.outdated_targets(after=(0, ""), limit=20)

    lookup = "update library.local_album_discogs_lookups set {} where album_key = (select album_key" \
             " from library.local_albums where id = %s)"
    assert change(lookup.format("search_version = 5, request_count = 14")) == nobody
    assert change(lookup.format("request_count = 20")) == asked, "a master's editions were cut off"
    assert change(lookup.format("request_count = null")) == nobody
    assert change("update library.local_tracks set title = 'Opening -Karaoke-' where album_id = %s") == asked
    assert change("update library.local_tracks set title = 'Karaoke' where album_id = %s") == nobody
    assert change("insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, track_number,"
                  " metadata) select library_id, id, artist_id, 'dl-more-' || number, 'Song ' || number, number,"
                  " '{}'::jsonb from library.local_albums, generate_series(2, 3) number where id = %s") == asked
    assert change(lookup.format("reason = 'no_artist_found'")) == nobody, "there is no discography to read"


def test_an_album_carries_what_its_musicbrainz_release_says_of_its_edition(seeded):
    url, repository, artists, albums = seeded
    with isolatedPostgres._connect(url) as connection:
        connection.execute("update integration.musicbrainz_releases set country = 'GB',"
                           " media = '[{\"format\": \"CD\"}, {\"format\": null}]'::jsonb")
        connection.commit()
    due = {album["id"]: album for album in _queue_and_load(repository, artists["matched"])[1]}
    assert (due[albums["credited"]]["mb_country"], due[albums["credited"]]["mb_formats"]) == ("GB", ["CD"])
    assert (due[albums["lacking"]]["mb_country"], due[albums["lacking"]]["mb_formats"]) == (None, None)


def test_the_sweep_reads_the_answers_of_an_earlier_search_by_key_and_queues_an_unfound_artist_again(seeded):
    from music_app.services.musicbrainz_album_discogs_lookup_postgres import SEARCH_VERSION

    url, repository, artists, albums = seeded
    _discogs_identity(url, artists["unknown"], found=False)
    _answer(repository, artists["unknown"])
    _answer(repository, artists["matched"])
    assert repository.outdated_targets(after=(0, ""), limit=20) == ([], None), "current answers"
    with isolatedPostgres._connect(url) as connection:
        connection.execute("update library.local_album_discogs_lookups set search_version = %s", (SEARCH_VERSION - 3,))
        connection.commit()
    found, after = [], (0, "")
    while after is not None:
        targets, after = repository.outdated_targets(after=after, limit=1)
        assert len(targets) <= 1
        found += targets
    assert sorted(target["local_artist_id"] for target in found) == sorted([artists["unknown"], artists["matched"]])
    assert repository.enqueue(local_artist_id=artists["unknown"], reason="earlier_search", observed_at=NOW) == 1
    assert repository.enqueue(local_artist_id=artists["unknown"], reason="earlier_search", observed_at=NOW) == 0


def _release_with(url, key, artist_id, **columns):
    """A release decided for the artist's album of two files, with the given pairing columns."""
    with isolatedPostgres._connect(url) as connection:
        library_id = connection.execute("select library_id from library.local_albums limit 1").fetchone()["library_id"]
        album_id = connection.execute(
            "insert into library.local_albums (library_id, artist_id, album_key, title, metadata)"
            " values (%s, %s, %s, %s, '{}'::jsonb) returning id",
            (library_id, artist_id, f"dl-{key}", f"Album {key}")).fetchone()["id"]
        for number in (1, 2):
            connection.execute(
                "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, track_number,"
                " duration_seconds, metadata) values (%s, %s, %s, %s, %s, %s, 200, '{}'::jsonb)",
                (library_id, album_id, artist_id, f"dl-{key}-{number}", f"Song {number}", number))
        connection.execute(
            "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
            " release_mbid, signals, decision_source, matcher_version, observed_at, track_pairing,"
            " unpaired_release_positions, no_matching_edition, uncertain_evidence)"
            " values (%s, %s, 'release', %s, %s, '{track_list}', 'automatic', 12, %s, %s::jsonb, %s::jsonb, %s, %s::text[])",
            (library_id, f"dl-{key}", GROUP, RELEASE, NOW, json.dumps(columns.get("pairing", [])),
             json.dumps(columns.get("unpaired", [])), columns.get("no_matching_edition", False), columns.get("uncertain")))
        connection.commit()
    return album_id


def test_g8_a_release_missing_some_files_or_tracks_is_asked_for_an_edition_that_has_them(seeded):
    url, repository, artists, albums = seeded
    pair = {"disc_number": 1, "track_number": 1, "release_disc": 1, "release_position": 1}
    whole = [pair, {**pair, "track_number": 2, "release_position": 2}]
    lacking = {
        "unpaired": _release_with(url, "unpaired", artists["matched"], pairing=whole,
                                  unpaired=[{"release_disc": 1, "release_position": 3}]),
        "one-file": _release_with(url, "one-file", artists["matched"], pairing=[pair]),
        "no-edition": _release_with(url, "no-edition", artists["matched"], pairing=whole, no_matching_edition=True)}
    complete = _release_with(url, "complete", artists["matched"], pairing=whole)
    _job, due = _queue_and_load(repository, artists["matched"])
    reasons = {album["id"]: (album["reason"], album["mb_state"]) for album in due}
    assert {reasons[album_id] for album_id in lacking.values()} == {("musicbrainz_tracks_missing", "release")}
    assert complete not in reasons and albums["agreed"] not in reasons


def test_a_match_with_uncertain_evidence_is_asked_and_only_one_with_tracks_over_or_missing_can_lack_an_edition(seeded):
    url, repository, artists, _albums = seeded
    pair = {"disc_number": 1, "track_number": 1, "release_disc": 1, "release_position": 1}
    whole = [pair, {**pair, "track_number": 2, "release_position": 2}]
    extra = _release_with(url, "extra", artists["matched"], pairing=whole, uncertain=["bonus_extras"])
    shifted = _release_with(url, "shifted", artists["matched"], pairing=whole, uncertain=["speed_shifted"])
    certain = _release_with(url, "certain", artists["matched"], pairing=whole)
    _job, due = _queue_and_load(repository, artists["matched"])
    asked = {album["id"]: (album["reason"], album["tracks_over_or_missing"]) for album in due}
    assert asked[extra] == ("musicbrainz_tracks_missing", True)
    assert asked[shifted] == ("musicbrainz_tracks_missing", False)
    assert certain not in asked


def test_albums_decided_before_the_length_label_are_marked_once_and_no_other(seeded):
    from pathlib import Path

    from music_app.services.musicbrainz_problem_labels import LENGTHS_DIFFER_SIGNALS

    url, _repository, artists, _albums = seeded
    listed = {_release_with(url, signal, artists["matched"]) for signal in LENGTHS_DIFFER_SIGNALS}
    _release_with(url, "plain", artists["matched"])
    with isolatedPostgres._connect(url) as connection:
        for key in LENGTHS_DIFFER_SIGNALS:
            connection.execute("update library.local_album_musicbrainz_releases set signals = array[%s]"
                               " where album_key = %s", (key, f"dl-{key}"))
        connection.execute("delete from library.problematic_index_dirty_albums")
        connection.execute((Path(__file__).resolve().parents[2] / "migrations" / "postgres"
                            / "0944_mark_albums_whose_lengths_differ_for_problematic_index.sql").read_text("utf-8"))
        marked = {row["album_id"] for row in connection.execute(
            "select album_id from library.problematic_index_dirty_albums").fetchall()}
    assert marked == listed


def test_g8_an_answer_keeps_what_musicbrainz_lacks(seeded):
    url, repository, artists, albums = seeded
    job, due = _queue_and_load(repository, artists["matched"])
    repository.record(job_id=job["id"], worker_id="worker", album=due[0], found=None, observed_at=NOW,
                      mb_needs_update="files_edition")
    with isolatedPostgres._connect(url) as connection:
        assert connection.execute(
            "select mb_needs_update from library.local_album_discogs_lookups lookups"
            " join library.local_albums albums using (library_id, album_key) where albums.id = %s",
            (due[0]["id"],)).fetchone()["mb_needs_update"] == "files_edition"


def test_g8_the_one_time_backfill_queues_each_artist_neither_provider_found_once_and_is_idempotent(seeded):
    from pathlib import Path

    url, _repository, artists, _albums = seeded
    _discogs_identity(url, artists["unknown"], found=False)
    backfill = (Path(__file__).resolve().parents[2] / "migrations" / "postgres"
                / "0452_record_editions_musicbrainz_lacks.sql").read_text(encoding="utf-8")
    with isolatedPostgres._connect(url) as connection:
        connection.execute("delete from ops.metadata_enrichment_jobs where job_kind = 'album_discogs_lookup'")
        connection.execute(backfill)
        connection.execute(backfill)
        rows = connection.execute(
            "select local_artist_id, state, reason from ops.metadata_enrichment_jobs"
            " where job_kind = 'album_discogs_lookup'").fetchall()
    assert [(row["local_artist_id"], row["state"], row["reason"]) for row in rows] == [
        (artists["unknown"], "queued", "no_artist_found_backfill")]
