"""A release group's title is a comparison input (a series heading before it, album_title_target), so on a real
isolated Postgres a stored group whose title really changes marks the albums whose decision names a release of
it (0481), and 0481 marks once each stored album whose release title is longer than and ends with its group's."""
from __future__ import annotations

from pathlib import Path

from music_app.services.musicbrainz_release_identity import MusicBrainzAlbumReleaseProcessor
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_release_identity_postgres import GROUP, NOW, FakeResolverClient, _outcome, _seed

MIGRATION = Path(__file__).resolve().parents[2] / "migrations" / "postgres" / "0481_mark_release_group_title_changes.sql"
OTHER_GROUP = "00000000-0000-4000-8000-0000000000b2"


def _decided(monkeypatch):
    setup_url, repository, _ids, _albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module

    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: _outcome(context))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    repository.enqueue(reason="test", observed_at=NOW)
    while processor.process_next(worker_id="w").get("processed", True):
        pass
    return setup_url


def _marked(connection):
    return sorted(row["album_key"] for row in connection.execute(
        "select albums.album_key from library.musicbrainz_correction_refresh_marks marks"
        " join library.local_albums albums on albums.id = marks.album_id").fetchall())


def _clear(connection):
    connection.execute("delete from library.musicbrainz_correction_refresh_marks")


def test_a_group_title_that_really_changes_marks_the_albums_of_its_releases_and_nothing_else_does(monkeypatch):
    setup_url = _decided(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _clear(connection)
        # The matching run rewrites its groups: an unchanged title, or another column, marks nothing.
        connection.execute("update integration.musicbrainz_release_groups set title = title")
        connection.execute("update integration.musicbrainz_release_groups set genres = '[]'::jsonb")
        assert _marked(connection) == []

        connection.execute("update integration.musicbrainz_release_groups set title = 'Cedar'")
        assert _marked(connection) == ["rel-cedar"]

        # A group no stored release names marks nothing when it is renamed.
        _clear(connection)
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, 'Elsewhere', now())",
                           (OTHER_GROUP,))
        connection.execute("update integration.musicbrainz_release_groups set title = 'Far Elsewhere'"
                           " where mbid = %s", (OTHER_GROUP,))
        assert _marked(connection) == []


def test_a_group_saved_with_its_title_unchanged_reads_no_release_decision(monkeypatch):
    """0953: the marks' join is not even planned then. Planning it reads the ends of the decisions' release index,
    a table row each where the page was written since the last vacuum, as every page of this test is."""
    setup_url = _decided(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, 'Elsewhere', %s)", (OTHER_GROUP, NOW))
        connection.execute(
            "insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, refreshed_at)"
            " select md5('release ' || n)::uuid, %s, 'Release ' || n, %s from generate_series(1, 300) n",
            (OTHER_GROUP, NOW))
        connection.execute(
            "insert into library.local_albums (library_id, artist_id, album_key, title)"
            " select library_id, artist_id, 'planned-' || n, 'Planned ' || n"
            " from library.local_albums cross join generate_series(1, 300) n where album_key = 'rel-cedar'")
        connection.execute(
            "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
            " release_mbid, matcher_version, observed_at, match_quality)"
            " select library_id, 'planned-' || n, 'release', %s, md5('release ' || n)::uuid, 4, %s, 'order_exact'"
            " from library.local_albums cross join generate_series(1, 300) n where album_key = 'rel-cedar'",
            (OTHER_GROUP, NOW))
        connection.execute("analyze integration.musicbrainz_releases")
        connection.execute("analyze library.local_album_musicbrainz_releases")
        # This trigger alone: the group's other triggers have reads of their own.
        connection.execute("alter table integration.musicbrainz_release_groups disable trigger user")
        connection.execute("alter table integration.musicbrainz_release_groups"
                           " enable trigger musicbrainz_correction_release_group_update")

        def decisions_read():
            return connection.execute(
                "select seq_tup_read + coalesce(idx_tup_fetch, 0) as rows from pg_stat_xact_user_tables"
                " where schemaname = 'library' and relname = 'local_album_musicbrainz_releases'").fetchone()["rows"]

        before = decisions_read()
        connection.execute("update integration.musicbrainz_release_groups set title = title")
        assert decisions_read() == before

        _clear(connection)
        connection.execute("update integration.musicbrainz_release_groups set title = 'Cedar' where mbid = %s", (GROUP,))
        assert decisions_read() > before, "the counter sees the trigger's reads"
        assert _marked(connection) == ["rel-cedar"]
        connection.rollback()


def test_the_migration_marks_once_each_album_whose_release_title_puts_a_heading_before_its_groups(monkeypatch):
    setup_url = _decided(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        # The release's title is its group's: the migration marks nothing.
        _clear(connection)
        connection.execute(MIGRATION.read_text(encoding="utf-8"))
        assert _marked(connection) == []

        connection.execute("update integration.musicbrainz_releases set title = 'Lantern Collection, XV: Amber Cedar'"
                           " where release_group_mbid = %s", (GROUP,))
        _clear(connection)
        connection.execute(MIGRATION.read_text(encoding="utf-8"))
        assert _marked(connection) == ["rel-cedar"]
        connection.rollback()  # the function 0481 creates again is not the one in use (0953)
