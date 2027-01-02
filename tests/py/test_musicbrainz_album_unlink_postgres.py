"""The one unlink service behind Continue & Unlink and MusicBrainz Info's cleared MBID, on real
isolated PostgreSQL (it changes one album only)."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from music_app.services.musicbrainz_lookup_queue_postgres import MANUAL_LOOKUP_PRIORITY
from tests.e2e.support import isolatedPostgres
from tests.py.test_edits_always_save_rows_postgres import (  # noqa: F401 (live fixture)
    ALBUM, _post_edit, _rows, edit_route,
)
from tests.py.test_musicbrainz_artist_migration_postgres import _dedicated_database_urls_or_skip

NOW = datetime(2026, 11, 22, 8, 0, tzinfo=timezone.utc)
BAND = "b5c6e1ad-4f5a-4b1a-9a1e-0123456789ab"
GROUP = "c6d7e8f9-0a1b-4c2d-8e3f-0123456789ab"
RELEASE = "d7e8f9a0-1b2c-4d3e-8f4a-0123456789ab"


@pytest.fixture
def album_pair(monkeypatch):
    """Two matched albums of one band, each with a match, an identity, an exception and an
    applied correction."""
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute(
            "select library.libraries.id from app.bootstrap_owners join library.libraries"
            " on library.libraries.owner_account_id = app.bootstrap_owners.account_id"
            " where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'").fetchone()["id"]
        connection.execute(
            "insert into integration.musicbrainz_artists (mbid, canonical_name, sort_name, artist_kind, refreshed_at)"
            " values (%s, 'Vela', 'Vela', 'Group', %s)", (BAND, NOW))
        connection.execute(
            "insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
            " values (%s, 'Resolvance', %s)", (GROUP, NOW))
        connection.execute(
            "insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, refreshed_at)"
            " values (%s, %s, 'Resolvance', %s)", (RELEASE, GROUP, NOW))
        artist_id = connection.execute(
            "insert into library.local_artists (library_id, artist_key, name, metadata)"
            " values (%s, 'ul-vela', 'Vela', '{}'::jsonb) returning id", (library_id,)).fetchone()["id"]
        # Two releases of one title: a library holds one album per artist, title, year and edition.
        for key, year in (("ul-chosen", 2001), ("ul-other", 2002)):
            connection.execute(
                "insert into library.local_albums (library_id, artist_id, album_key, title, release_year,"
                " corrected_title, corrected_release_year, metadata)"
                " values (%s, %s, %s, 'resolvance', %s, 'Resolvance', 1977, '{}'::jsonb)",
                (library_id, artist_id, key, year))
            connection.execute(
                "insert into library.local_album_musicbrainz_releases (library_id, album_key, state,"
                " release_group_mbid, release_mbid, matcher_version, observed_at)"
                " values (%s, %s, 'release', %s, %s, 1, %s)", (library_id, key, GROUP, RELEASE, NOW))
            connection.execute(
                "insert into library.local_album_artist_identities (library_id, album_key, artist_mbid, matcher_version)"
                " values (%s, %s, %s, 4)", (library_id, key, BAND))
            connection.execute(
                "insert into library.local_album_tag_exceptions (library_id, album_key, field, user_value,"
                " musicbrainz_value, release_mbid, origin, created_at)"
                " values (%s, %s, 'album_artist', 'The Vela Collective', 'Vela', %s, 'confirmed_edit', %s)",
                (library_id, key, RELEASE, NOW))
            connection.execute(
                "insert into library.local_album_musicbrainz_corrections (library_id, album_key, signature,"
                " release_mbid, correction_count, computed_at) values (%s, %s, 's', %s, 1, %s)",
                (library_id, key, RELEASE, NOW))
            connection.execute(
                "insert into library.local_album_musicbrainz_correction_rows (library_id, album_key, field,"
                " current_value, proposed_value, kind, mode)"
                " values (%s, %s, 'album', 'resolvance', 'Resolvance', 'case', 'auto')", (library_id, key))
            # An album holds a song: nothing is looked up for a row without one.
            connection.execute(
                "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
                " track_number, duration_seconds, metadata) select library_id, id, artist_id, album_key || '-1',"
                " 'Song', 1, 1, 200, '{}'::jsonb from library.local_albums where library_id = %s and album_key = %s",
                (library_id, key))
        connection.commit()
    return setup_url, library_id


def _unlink(url, library_id, album_key="ul-chosen", *, commit=True):
    from music_app.services.musicbrainz_album_unlink import unlink

    with isolatedPostgres._connect(url) as connection:
        result = unlink(connection, library_id, album_key, None, NOW)
        if commit:
            connection.commit()
        else:
            connection.rollback()
    return result


def _count(url, table, album_key):
    with isolatedPostgres._connect(url) as connection:
        return connection.execute(
            f"select count(*) as n from {table} where album_key = %s", (album_key,)).fetchone()["n"]


_REMOVED = (
    "library.local_album_musicbrainz_releases", "library.local_album_artist_identities",
    "library.local_album_tag_exceptions", "library.local_album_musicbrainz_corrections",
    "library.local_album_musicbrainz_correction_rows",
)


@pytest.mark.parametrize("table", _REMOVED)
def test_unlink_removes_it_from_this_album_only(album_pair, table):
    url, library_id = album_pair
    assert _unlink(url, library_id) is True
    assert _count(url, table, "ul-chosen") == 0
    assert _count(url, table, "ul-other") == 1


def test_unlink_removes_its_queue_counts_but_keeps_a_finished_splits(album_pair):
    url, library_id = album_pair
    with isolatedPostgres._connect(url) as connection:
        for key in ("ul-chosen", "ul-other"):
            for section, grouping in (("applied", "case"), ("needed", ""), ("applied", "one_file_split"),
                                      ("applied", "files_convert")):
                connection.execute(
                    "insert into library.local_album_musicbrainz_correction_groups (library_id, album_key, section,"
                    " grouping, sort_title, row_count) values (%s, %s, %s, %s, 'resolvance', 1)",
                    (library_id, key, section, grouping))
            connection.execute(
                "insert into library.replaced_file_changes (library_id, album_key, field, current_value,"
                " proposed_value, kind, run_id, old_files) values (%s, %s, 'split', 'One.ape', '9',"
                " 'one_file_split', gen_random_uuid(), '{}'::jsonb)", (library_id, key))
        connection.commit()
    assert _unlink(url, library_id) is True
    with isolatedPostgres._connect(url) as connection:
        left = connection.execute("select album_key, section, grouping from"
                                  " library.local_album_musicbrainz_correction_groups").fetchall()
    groups = [(row["section"], row["grouping"]) for row in left if row["album_key"] == "ul-chosen"]
    assert groups == [("applied", "one_file_split")]
    assert len([row for row in left if row["album_key"] == "ul-other"]) == 4


def test_unlink_marks_the_album_as_suggestions_only(album_pair):
    url, library_id = album_pair
    _unlink(url, library_id)
    with isolatedPostgres._connect(url) as connection:
        rows = connection.execute(
            "select album_key, unlinked_release_group_mbid::text as g, unlinked_release_mbid::text as r"
            " from library.local_album_release_unlinks").fetchall()
    assert [(row["album_key"], row["g"], row["r"]) for row in rows] == [("ul-chosen", GROUP, RELEASE)]


def test_unlink_shows_the_tags_again(album_pair):
    url, library_id = album_pair
    _unlink(url, library_id)
    with isolatedPostgres._connect(url) as connection:
        shown = {row["album_key"]: (row["corrected_title"], row["corrected_release_year"]) for row in connection.execute(
            "select album_key, corrected_title, corrected_release_year from library.local_albums"
            " where album_key like 'ul-%'").fetchall()}
    assert shown == {"ul-chosen": (None, None), "ul-other": ("Resolvance", 1977)}


def test_unlink_starts_the_albums_look_up_at_once_and_once(album_pair):
    url, library_id = album_pair
    _unlink(url, library_id)
    assert _unlink(url, library_id) is False
    with isolatedPostgres._connect(url) as connection:
        rows = connection.execute(
            "select requests.album_key, requests.state, requests.batch_id is not null as card, jobs.state as job,"
            " jobs.priority from ops.musicbrainz_lookup_requests requests"
            " left join ops.metadata_enrichment_jobs jobs on jobs.id = requests.job_id").fetchall()
    assert [(row["album_key"], row["state"], row["card"], row["job"], row["priority"]) for row in rows] == [
        ("ul-chosen", "running", True, "queued", MANUAL_LOOKUP_PRIORITY)]


def test_unlink_belongs_to_the_callers_transaction(album_pair):
    url, library_id = album_pair
    _unlink(url, library_id, commit=False)
    assert _count(url, "library.local_album_musicbrainz_releases", "ul-chosen") == 1
    assert _count(url, "library.local_album_release_unlinks", "ul-chosen") == 0
    assert _count(url, "ops.musicbrainz_lookup_requests", "ul-chosen") == 0


def test_an_album_without_a_match_is_left_alone(album_pair):
    url, library_id = album_pair
    assert _unlink(url, library_id, "ul-missing") is False
    assert _count(url, "ops.musicbrainz_lookup_requests", "ul-missing") == 0


def test_a_pick_ends_suggestions_only(album_pair):
    from music_app.services.musicbrainz_album_unlink import end_suggestions_only

    url, library_id = album_pair
    _unlink(url, library_id)
    with isolatedPostgres._connect(url) as connection:
        end_suggestions_only(connection, library_id, "ul-chosen")
        connection.commit()
    assert _count(url, "library.local_album_release_unlinks", "ul-chosen") == 0


def test_live_an_album_unlinked_in_edit_tags_can_be_renamed_there_afterwards(edit_route):  # noqa: F811
    """The unlink looks the album up again, and that look-up is kept: the next rename, through the same route, has
    to save in the files and in the library, with the look-up still the album's."""
    from mutagen.id3 import ID3

    route = edit_route
    with isolatedPostgres._connect(route.setup_url) as connection:
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, %s, %s)", (GROUP, ALBUM, NOW))
        connection.execute("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, refreshed_at)"
                           " values (%s, %s, %s, %s)", (RELEASE, GROUP, ALBUM, NOW))
        connection.execute("insert into library.local_album_musicbrainz_releases (library_id, album_key, state,"
                           " release_group_mbid, release_mbid, matcher_version, observed_at)"
                           " select library_id, album_key, 'release', %s, %s, 1, %s from library.local_albums"
                           " where album_key = %s", (GROUP, RELEASE, NOW, route.album["album_key"]))
        connection.commit()

    def rename(title, page, choice=None):
        status, payload, _elapsed = _post_edit(
            route, {path: {"album": title} for path in route.entries}, album=page, choice=choice)
        assert status == 200 and payload.get("ok") is True, (title, status, payload)
        (album,) = _rows(route.setup_url, "select id, album_key, title from library.local_albums"
                                          " where exists (select 1 from library.local_tracks"
                                          " where album_id = local_albums.id)")
        assert album["title"] == title
        assert {str(ID3(path).get("TALB")) for path in route.entries} == {title}
        return {"album_id": album["id"], "key": album["album_key"], "name": title}

    looked_up = "select album_key from ops.musicbrainz_lookup_requests where target_kind = 'album'"
    page = rename("Harbour Lights", None, choice="unlink")
    assert _rows(route.setup_url, "select 1 from library.local_album_musicbrainz_releases") == [], "unlinked"
    assert [row["album_key"] for row in _rows(route.setup_url, looked_up)] == [page["key"]]

    page = rename("Copper Morning", page)

    assert [row["album_key"] for row in _rows(route.setup_url, looked_up)] == [page["key"]]
