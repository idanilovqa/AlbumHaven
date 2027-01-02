"""An album in its release's order whose titles stand on each other's songs, on real isolated PostgreSQL: decided and
stored by the background worker and by a MusicBrainz ID a user enters, then listed as one change that waits."""
from __future__ import annotations

import pytest

from music_app.services.musicbrainz_album_info import verify_reference
from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService
from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository
from music_app.services.musicbrainz_release_identity import MusicBrainzAlbumReleaseProcessor
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_album_info import GROUP, RELEASE, Client, _group
from tests.py.test_musicbrainz_album_info import _release as info_release
from tests.py.test_musicbrainz_album_info_postgres import _verified, album  # noqa: F401 (fixture)
from tests.py.test_musicbrainz_problem_lifecycle_postgres import NOW as INFO_NOW
from tests.py.test_musicbrainz_release_identity import ARTIST, _client
from tests.py.test_musicbrainz_release_identity_postgres import NOW, _seed

# The release's songs. The files stand in this order with these lengths; the last two titles are exchanged.
SONGS = [("Amber Lantern", 173), ("Birch Lantern", 196), ("Cinder Lantern", 219), ("Dusk Lantern", 242),
         ("Ember Lantern", 265), ("Fallow Lantern", 288), ("Gorse Lantern", 311), ("Heron Lantern", 334)]
TAGS = [(title, seconds) for title, (_own, seconds) in zip(
    [title for title, _seconds in SONGS[:6]] + ["Heron Lantern", "Gorse Lantern"], SONGS)]
WAITING = [(7, "Heron Lantern", "Gorse Lantern", "track_order", "pending"),
           (8, "Gorse Lantern", "Heron Lantern", "track_order", "pending")]


def _songs(connection, album_key, tags=TAGS):
    """The album's files become ``tags``: title and length, numbered in order."""
    found = connection.execute("select id, library_id, artist_id from library.local_albums where album_key = %s",
                               (album_key,)).fetchone()
    connection.execute("delete from library.local_tracks where album_id = %s", (found["id"],))
    for number, (title, seconds) in enumerate(tags, start=1):
        connection.execute(
            "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
            " track_number, duration_seconds, metadata) values (%s, %s, %s, %s, %s, 1, %s, %s, '{}'::jsonb)",
            (found["library_id"], found["id"], found["artist_id"], f"{album_key}-song-{number}", title, number,
             seconds))


def _stored(setup_url, album_key):
    with isolatedPostgres._connect(setup_url) as connection:
        row = connection.execute(
            "select state, match_quality, track_order_cause, track_order_differs"
            " from library.local_album_musicbrainz_releases where album_key = %s", (album_key,)).fetchone()
        moved = connection.execute("select count(*) as moved from library.local_album_musicbrainz_proposals"
                                   " where album_key = %s and kind = 'track_order'", (album_key,)).fetchone()["moved"]
    return tuple(row.values()) if row else None, moved


def _waiting(setup_url, album_key, now):
    """The album's title changes, and the rows its one waiting track order change lists."""
    repository = MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    repository.refresh(observed_at=now)
    titles = sorted((row["track_number"], row["current_value"], row["proposed_value"], row["kind"], row["state"])
                    for row in repository.album_rows(album_key=album_key) if row["field"] == "title")
    albums = MusicBrainzCorrectionService(repository, now=lambda: now).edits_queue_page(
        section="review", kind="track_order", after=None, limit=50)["albums"]
    return titles, [(found["album_key"], len(found["rows"])) for found in albums]


def test_the_worker_stores_an_album_in_order_with_two_exchanged_titles_and_lists_them_as_one_change(monkeypatch):
    setup_url, repository, ids, albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.local_tracks where album_id = %s", (albums["harbor"],))
        connection.execute("delete from library.local_albums where id = %s", (albums["harbor"],))
        connection.execute("insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at)"
                           " values (%s, 'Varrow', %s)", (ARTIST, NOW))
        connection.execute("update library.local_artist_musicbrainz_matches set artist_mbid = %s"
                           " where local_artist_id = %s", (ARTIST, ids["amber"]))
        connection.execute("update library.local_artists set name = 'Varrow' where id = %s", (ids["amber"],))
        connection.execute("update library.local_albums set title = 'Ashen Wings', release_year = 2000 where id = %s",
                           (albums["cedar"],))
        _songs(connection, "rel-cedar")
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=_client(remote_tracks=SONGS),
                                                 now=lambda: NOW)
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)

    assert processor.process_next(worker_id="w")["state"] == "succeeded"

    # The files are in order, so none of them moves; only the two titles wait.
    assert _stored(setup_url, "rel-cedar") == (("release", "order_exact", "titles_on_wrong_files", False), 0)
    assert _waiting(setup_url, "rel-cedar", NOW) == (WAITING, [("rel-cedar", 2)])


def test_an_entered_release_stores_the_same_finding_and_lists_the_same_one_change(album):  # noqa: F811
    setup_url = album["setup_url"]
    with isolatedPostgres._connect(setup_url) as connection:
        _songs(connection, "info-album")
    release = info_release(titles=[title for title, _seconds in SONGS])
    for track, (_title, seconds) in zip(release["media"][0]["tracks"], SONGS):
        track["length"] = seconds * 1000
    local = [{"disc_number": 1, "track_number": number, "title": title, "duration_seconds": seconds}
             for number, (title, seconds) in enumerate(TAGS, start=1)]
    verified = verify_reference(RELEASE, client=Client(groups={GROUP: _group()}, releases={RELEASE: release}),
                                album={"title": "Harbour Lights", "year": None, "tracks": local})

    assert album["save"](verified) == "saved"

    assert _stored(setup_url, "info-album") == (("release", "order_exact", "titles_on_wrong_files", False), 0)
    assert _waiting(setup_url, "info-album", INFO_NOW) == (WAITING, [("info-album", 2)])


@pytest.mark.parametrize("quality,cause", [
    ("order_exact", "alphabetical_order"), ("order_exact", "songs_exchanged"), ("ambiguous", "titles_on_wrong_files")])
def test_no_other_cause_goes_with_files_in_order_and_none_with_an_unclear_pairing(album, quality, cause):  # noqa: F811
    from psycopg.errors import CheckViolation

    assert album["save"](_verified()) == "saved"
    with isolatedPostgres._connect(album["setup_url"]) as connection, pytest.raises(CheckViolation) as refused:
        connection.execute("update library.local_album_musicbrainz_releases set match_quality = %s,"
                           " track_order_differs = %s, track_order_cause = %s where album_key = 'info-album'",
                           (quality, quality == "ambiguous", cause))
    assert refused.value.diag.constraint_name == "local_album_musicbrainz_releases_track_order_check"
