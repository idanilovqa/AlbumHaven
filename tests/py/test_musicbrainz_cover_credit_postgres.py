"""Cover credits on real isolated PostgreSQL (0762): track recordings filled a keyed batch at a time, the works
they cover waiting for their original band, and Album Details reading the band by key.

Each test owns a freshly migrated isolated database (schemas dropped and re-applied).
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from music_app.services.musicbrainz_cover_credits import store_cover_credits
from music_app.services.musicbrainz_release_identity_postgres import MusicBrainzReleaseIdentityPostgresRepository
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_artist_migration_postgres import leave_setup_database_migrated  # noqa: F401
from tests.py.test_musicbrainz_series_postgres import NOW, _database

pytestmark = pytest.mark.usefixtures("leave_setup_database_migrated")

GROUP = "00000000-0000-4000-8000-000000000441"
RELEASE = "00000000-0000-4000-8000-000000000442"
OTHER_RELEASE = "00000000-0000-4000-8000-000000000443"
COVER = "00000000-0000-4000-8000-000000000444"
OWN = "00000000-0000-4000-8000-000000000445"
WORK = "00000000-0000-4000-8000-000000000446"
ORIGINAL = "00000000-0000-4000-8000-000000000447"
BAND = "00000000-0000-4000-8000-000000000448"


def _seed(monkeypatch, albums=1):
    """Albums of two tracks, "Steel Gate" and "Own Song", each certainly matched to RELEASE."""
    setup_url, library_id = _database(monkeypatch)
    ids = []
    with isolatedPostgres._connect(setup_url) as connection:
        artist = connection.execute(
            "insert into library.local_artists (library_id, artist_key, name, sort_name, metadata)"
            " values (%s, 'harrow', 'Harrow Lane', 'Harrow Lane', '{}'::jsonb) returning id",
            (library_id,)).fetchone()["id"]
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, 'Night Roads', %s)", (GROUP, NOW))
        for release in (RELEASE, OTHER_RELEASE):
            connection.execute("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title,"
                               " refreshed_at) values (%s, %s, 'Night Roads', %s)", (release, GROUP, NOW))
        for index in range(albums):
            key = f"night-roads-{index}"
            album = connection.execute(
                "insert into library.local_albums (library_id, artist_id, album_key, title, metadata)"
                " values (%s, %s, %s, %s, '{}'::jsonb) returning id",
                (library_id, artist, key, f"Night Roads {index}")).fetchone()["id"]
            for number, title in enumerate(("Steel Gate", "Own Song"), 1):
                connection.execute(
                    "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
                    " track_number, duration_seconds, metadata) values (%s, %s, %s, %s, %s, 1, %s, 200, '{}'::jsonb)",
                    (library_id, album, artist, f"{key}-{number}", title, number))
            connection.execute(
                "insert into library.local_album_musicbrainz_releases (library_id, album_key, state,"
                " release_group_mbid, release_mbid, match_quality, decision_source, matcher_version, observed_at)"
                " values (%s, %s, 'release', %s, %s, 'order_exact', 'automatic', 9, %s)",
                (library_id, key, GROUP, RELEASE, NOW))
            ids.append(album)
    repository = MusicBrainzReleaseIdentityPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    return setup_url, repository, library_id, ids


RELEASE_WORKS = {"classification": "complete", "release": {"id": RELEASE, "media": [{"position": 1, "tracks": [
    {"position": 1, "title": "Steel Gate", "recording_id": COVER, "cover_of_work": WORK},
    {"position": 2, "title": "Own Song", "recording_id": OWN, "cover_of_work": None}]}]}}


class Mirror:
    def __init__(self):
        self.asked = []

    def lookup_release_recording_works(self, mbid):
        self.asked.append(mbid)
        return RELEASE_WORKS

    def work_original_artist(self, mbid):
        self.asked.append(mbid)
        return {"classification": "complete", "state": "found", "original_recording_mbid": ORIGINAL,
                "original_artist_credit": [{"name": "Ironvale", "artist_mbid": BAND, "artist_name": "Ironvale",
                                            "join_phrase": ""}]}


def _decision(setup_url, key="night-roads-0"):
    with isolatedPostgres._connect(setup_url) as connection:
        return connection.execute("select track_recordings from library.local_album_musicbrainz_releases"
                                  " where album_key = %s", (key,)).fetchone()["track_recordings"]


def test_the_waiting_albums_are_filled_a_batch_at_a_time_with_one_read_per_release(monkeypatch):
    setup_url, repository, _library, _ids = _seed(monkeypatch, albums=3)

    batch = repository.track_recordings_batch(limit=2)
    assert (len(batch["albums"]), batch["waiting"]) == (2, 3)
    assert batch["albums"][0]["tracks"] == [{"title": "Steel Gate", "disc_number": 1, "track_number": 1},
                                            {"title": "Own Song", "disc_number": 1, "track_number": 2}]

    mirror = Mirror()
    result = store_cover_credits(repository, mirror, observed_at=NOW)

    assert mirror.asked == [RELEASE], "one read for every album of the release"
    assert result["cover_credits"] == {"stored": 3, "waiting": 0}
    assert _decision(setup_url) == [{"disc_number": 1, "track_number": 1, "recording_mbid": COVER},
                                    {"disc_number": 1, "track_number": 2, "recording_mbid": OWN}]
    assert repository.cover_credit_backfill() == {"done": 3, "total": 3, "completed": False}
    assert repository.track_recordings_batch() == {"albums": [], "waiting": 0, "total": 0}
    assert repository.cover_credit_backfill()["completed"] is True, "the first batch that finds no album ends the pass"
    with isolatedPostgres._connect(setup_url) as connection:
        works = connection.execute("select recording_mbid::text, cover_of_work_mbid::text"
                                   " from integration.musicbrainz_recording_covers order by 1").fetchall()
        waiting = connection.execute("select work_mbid::text, state from integration.musicbrainz_work_originals"
                                     ).fetchall()
    assert [tuple(row.values()) for row in works] == [(COVER, WORK), (OWN, None)]
    assert [tuple(row.values()) for row in waiting] == [(WORK, None)], "the covered work waits for its band"


def test_another_release_or_pairing_makes_the_album_wait_again(monkeypatch):
    setup_url, repository, _library, _ids = _seed(monkeypatch)
    store_cover_credits(repository, Mirror(), observed_at=NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        # The worker rewrites the same decision: nothing changes, nothing waits.
        connection.execute("update library.local_album_musicbrainz_releases set release_mbid = release_mbid,"
                           " track_pairing = track_pairing")
    assert _decision(setup_url) is not None
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_album_musicbrainz_releases set release_mbid = %s",
                           (OTHER_RELEASE,))
    assert _decision(setup_url) is None
    assert [album["release_mbid"] for album in repository.track_recordings_batch()["albums"]] == [OTHER_RELEASE]


def test_storing_track_recordings_marks_no_album_for_any_other_index(monkeypatch):
    """The first pass writes every decided album's row: nothing else may be computed again for it."""
    setup_url, repository, _library, _ids = _seed(monkeypatch, albums=3)

    def marked():
        with isolatedPostgres._connect(setup_url) as connection:
            tables = [row["name"] for row in connection.execute(
                "select format('%I.%I', schemaname, relname) as name from pg_stat_user_tables"
                " where schemaname = 'library' order by 1").fetchall()]
            return {name: connection.execute(f"select count(*) as n from {name}").fetchone()["n"] for name in tables}

    before = marked()
    store_cover_credits(repository, Mirror(), observed_at=NOW)
    changed = {name: count - before[name] for name, count in marked().items() if count != before[name]}
    assert changed == {"library.musicbrainz_cover_credit_backfills": 1}


def test_recordings_stored_for_a_release_the_album_no_longer_names_are_dropped(monkeypatch):
    setup_url, repository, library_id, _ids = _seed(monkeypatch)
    repository.store_track_recordings(
        albums=[{"library_id": library_id, "album_key": "night-roads-0", "release_mbid": OTHER_RELEASE,
                 "track_recordings": [{"disc_number": 1, "track_number": 1, "recording_mbid": COVER}]}],
        releases=[], observed_at=NOW)
    assert _decision(setup_url) is None


def _works(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        return [tuple(row.values()) for row in connection.execute(
            "select work_mbid::text, state, undetermined_way from integration.musicbrainz_work_originals"
            " order by work_mbid").fetchall()]


def test_the_way_a_work_ended_undetermined_is_stored_and_a_running_pass_makes_such_works_wait_again(monkeypatch):
    setup_url, repository, _library, _ids = _seed(monkeypatch)
    tied, many, found = (f"00000000-0000-4000-8000-00000000045{digit}" for digit in "123")
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("insert into integration.musicbrainz_work_originals (work_mbid) values (%s), (%s), (%s)",
                           (tied, many, found))
    repository.store_work_originals(observed_at=NOW, works=[
        {"work_mbid": tied, "state": "undetermined", "original_recording_mbid": None,
         "original_artist_credit": None, "undetermined_way": "tie"},
        {"work_mbid": many, "state": "undetermined", "original_recording_mbid": None,
         "original_artist_credit": None, "undetermined_way": "too_many_recordings"},
        {"work_mbid": found, "state": "found", "original_recording_mbid": ORIGINAL,
         "original_artist_credit": "Ironvale", "undetermined_way": None}])
    stored = [(tied, "undetermined", "tie"), (many, "undetermined", "too_many_recordings"), (found, "found", None)]
    assert _works(setup_url) == stored

    # No marker row: no pass, and nothing is touched.
    assert repository.reread_undetermined_works(now=NOW) is None
    assert _works(setup_url) == stored

    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("insert into integration.musicbrainz_work_original_rereads (total) values (2)")
    # A batch of one at a time: each undetermined work waits again once, in key order; the found one stays.
    assert repository.reread_undetermined_works(now=NOW, limit=1) == {"done": 1, "total": 2, "completed": False}
    assert _works(setup_url) == [(tied, None, None), stored[1], stored[2]]
    # Read again and undetermined again, it lies before the pass and is not taken a second time.
    repository.store_work_originals(observed_at=NOW, works=[
        {"work_mbid": tied, "state": "undetermined", "original_recording_mbid": None,
         "original_artist_credit": None, "undetermined_way": "tie"}])
    assert repository.reread_undetermined_works(now=NOW, limit=1) == {"done": 2, "total": 2, "completed": False}
    assert _works(setup_url) == [stored[0], (many, None, None), stored[2]]
    assert repository.reread_undetermined_works(now=NOW, limit=1) == {"done": 2, "total": 2, "completed": True}
    assert repository.reread_undetermined_works(now=NOW) is None, "a completed pass runs no more"
    assert _works(setup_url) == [stored[0], (many, None, None), stored[2]]


def test_a_covered_work_is_claimed_once_rests_a_day_after_a_failure_and_its_band_shows_on_the_track(monkeypatch):
    setup_url, repository, _library, ids = _seed(monkeypatch)
    store_cover_credits(repository, Mirror(), observed_at=NOW)

    assert repository.claim_work_originals(now=NOW) == [WORK]
    assert repository.claim_work_originals(now=NOW) == [], "held: another lane finds nothing"
    assert repository.claim_work_originals(now=NOW + timedelta(hours=23)) == []
    mirror = Mirror()
    result = store_cover_credits(repository, mirror, observed_at=NOW + timedelta(hours=25))
    assert (mirror.asked, result["cover_credits"]) == ([WORK], {"works": 1})
    assert repository.claim_work_originals(now=NOW + timedelta(days=30)) == [], "a found band is never asked again"

    from music_app.services.library_browse_postgres import (
        _album_musicbrainz_detail,
        _album_musicbrainz_release,
        _apply_musicbrainz_track_covers,
    )

    tracks = [{"disc_number": 1, "track_number": 1, "title": "Steel Gate"},
              {"disc_number": 1, "track_number": 2, "title": "Own Song"}]
    with isolatedPostgres._connect(setup_url) as connection:
        detail = _album_musicbrainz_detail(connection, ids[0], credit_keys=[])
        release = _album_musicbrainz_release(connection, ids[0], tracks, detail=detail)
    rows = _apply_musicbrainz_track_covers({"musicbrainz_release": release,
                                            "track_rows": [dict(track) for track in tracks]})["track_rows"]
    assert [row.get("cover_of_artist") for row in rows] == ["Ironvale", None]


def _browse_state(setup_url, work):
    with isolatedPostgres._connect(setup_url) as connection:
        return tuple(connection.execute(
            "select state, undetermined_way, recording_browse, recording_browse_ended_at is not null as ended"
            " from integration.musicbrainz_work_originals where work_mbid = %s", (work,)).fetchone().values())


def test_a_work_with_many_recordings_is_claimed_only_behind_the_marker_row_and_keeps_its_progress(monkeypatch):
    setup_url, repository, _library, _ids = _seed(monkeypatch)
    many, tied = (f"00000000-0000-4000-8000-00000000046{digit}" for digit in "12")
    undetermined = {"state": "undetermined", "original_recording_mbid": None, "original_artist_credit": None}
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("insert into integration.musicbrainz_work_originals (work_mbid) values (%s), (%s)",
                           (many, tied))
    repository.store_work_originals(observed_at=NOW, works=[
        {"work_mbid": many, **undetermined, "undetermined_way": "too_many_recordings"},
        {"work_mbid": tied, **undetermined, "undetermined_way": "tie"}])

    # No marker row: switched off, nothing is claimed.
    assert repository.claim_work_recording_browse(now=NOW) is None

    # The marker row, also a completed one, switches it on; only the work with too many recordings is taken.
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into integration.musicbrainz_work_original_rereads (total, completed_at) values (0, now())")
    assert repository.claim_work_recording_browse(now=NOW) == {"work_mbid": many, "progress": None}
    assert repository.claim_work_recording_browse(now=NOW) is None, "held: another lane finds nothing"

    # A stopped pass leaves the claim: the work is taken again a quarter of an hour later, not before.
    assert repository.claim_work_recording_browse(now=NOW + timedelta(minutes=14)) is None
    later = NOW + timedelta(minutes=16)
    assert repository.claim_work_recording_browse(now=later) == {"work_mbid": many, "progress": None}

    # Pages read: the next pass goes on from them at once.
    read = {"page": 20, "seen": 2000, "uncovered": True, "earliest": [
        {"id": ORIGINAL, "first-release-date": "1962-03", "artist-credit": [
            {"name": "Ironvale", "joinphrase": "", "artist": {"id": BAND, "name": "Ironvale"}}]}]}
    repository.store_work_recording_browse(work_mbid=many, progress=read, rests=False, observed_at=later)
    assert repository.claim_work_recording_browse(now=later) == {"work_mbid": many, "progress": read}

    # A read the mirror cut short keeps its pages and its claim.
    cut = {**read, "page": 25, "seen": 2500}
    repository.store_work_recording_browse(work_mbid=many, progress=cut, rests=True, observed_at=later)
    assert repository.claim_work_recording_browse(now=later + timedelta(minutes=14)) is None
    much_later = later + timedelta(minutes=16)
    assert repository.claim_work_recording_browse(now=much_later) == {"work_mbid": many, "progress": cut}

    # Beyond the pages read on a mirror: the stored reason stays, and the work is not begun again.
    repository.end_work_recording_browse(observed_at=much_later, work={
        "work_mbid": many, **undetermined, "undetermined_way": "too_many_recordings"})
    assert _browse_state(setup_url, many) == ("undetermined", "too_many_recordings", None, True)
    assert repository.claim_work_recording_browse(now=much_later + timedelta(days=30)) is None

    # Looked up anew (the pass that reads undetermined works again), it may be read further once more, and a
    # band found ends it for good.
    repository.store_work_originals(observed_at=much_later, works=[
        {"work_mbid": many, **undetermined, "undetermined_way": "too_many_recordings"}])
    assert repository.claim_work_recording_browse(now=much_later) == {"work_mbid": many, "progress": None}
    repository.end_work_recording_browse(observed_at=much_later, work={
        "work_mbid": many, "state": "found", "original_recording_mbid": ORIGINAL,
        "original_artist_credit": "Ironvale", "undetermined_way": None})
    assert _browse_state(setup_url, many) == ("found", None, None, True)
    assert repository.claim_work_recording_browse(now=much_later + timedelta(days=30)) is None
    assert _browse_state(setup_url, tied) == ("undetermined", "tie", None, False)
