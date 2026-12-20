"""Row 11 on real isolated PostgreSQL: the album's facts for "Saving makes a new album" in one keyed read."""
from __future__ import annotations

import pytest

from music_app.services.musicbrainz_new_album_check import NEW_ALBUM_FACTS_SQL, new_album_check
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_album_unlink_postgres import BAND, album_pair  # noqa: F401 (fixture)
from tests.py.test_musicbrainz_artist_migration_postgres import leave_setup_database_migrated  # noqa: F401

pytestmark = pytest.mark.usefixtures("leave_setup_database_migrated")


def _facts(url, album_key):
    with isolatedPostgres._connect(url) as connection:
        return dict(connection.execute(NEW_ALBUM_FACTS_SQL, {"album_key": album_key}).fetchone())


def test_one_read_gives_the_band_s_stored_releases_and_local_titles(album_pair):
    url, library_id = album_pair
    with isolatedPostgres._connect(url) as connection:
        artist_id = connection.execute("select artist_id from library.local_albums where album_key = 'ul-chosen'").fetchone()["artist_id"]
        connection.execute(
            "insert into library.local_artist_musicbrainz_matches (library_id, local_artist_id, artist_mbid, state,"
            " decision_source, evidence_summary) values (%s, %s, %s, 'matched', 'automatic', 'test')",
            (library_id, artist_id, BAND))
        connection.execute(
            "insert into library.local_albums (library_id, artist_id, album_key, title, metadata)"
            " values (%s, %s, 'ul-unmatched', 'Loose Ends', '{}'::jsonb)", (library_id, artist_id))
        connection.commit()

    facts = _facts(url, "ul-chosen")

    assert (facts["artist_name"], facts["artist_mbid"], facts["matched"]) == ("Vela", BAND, True)
    assert sorted(facts["local_titles"]) == ["Loose Ends", "resolvance"]
    assert facts["known"] == [{"title": "Resolvance", "year": None, "source": "musicbrainz",
                               "id": "c6d7e8f9-0a1b-4c2d-8e3f-0123456789ab"}]
    assert _facts(url, "ul-unmatched")["matched"] is False
    down = lambda *_: {"classification": "mirror_unavailable"}
    assert new_album_check(facts, "Resolvance Demos", down)["suggestions"] == facts["known"]
    assert new_album_check(facts, "Resolvanse", down)["new_album"] is False


def test_an_album_found_only_by_its_own_discogs_look_up_is_matched_and_its_title_known(album_pair):
    url, library_id = album_pair
    with isolatedPostgres._connect(url) as connection:
        artist_id = connection.execute("select artist_id from library.local_albums where album_key = 'ul-chosen'").fetchone()["artist_id"]
        connection.execute(
            "insert into library.local_albums (library_id, artist_id, album_key, title, metadata)"
            " values (%s, %s, 'ul-discogs', 'Harbor Lights', '{}'::jsonb)", (library_id, artist_id))
        connection.execute("insert into integration.discogs_releases (id, title, release_year, refreshed_at)"
                           " values (7301, 'Harbor Lights', '2006', now())")
        connection.execute(
            "insert into library.local_album_discogs_lookups (library_id, album_key, state, discogs_release_id,"
            " searched_signature, observed_at) values (%s, 'ul-discogs', 'found', 7301, 'sig', now())", (library_id,))
        connection.commit()

    facts = _facts(url, "ul-discogs")

    assert facts["matched"] is True
    assert {"title": "Harbor Lights", "year": "2006", "source": "discogs", "id": "7301"} in facts["known"]
    down = lambda *_: {"classification": "mirror_unavailable"}
    assert new_album_check(facts, "Harbor Lights Live", down)["new_album"] is True
