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

        # A group no stored release names marks nothing when it is stored or renamed.
        _clear(connection)
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, 'Elsewhere', now())",
                           (OTHER_GROUP,))
        connection.execute("update integration.musicbrainz_release_groups set title = 'Far Elsewhere'"
                           " where mbid = %s", (OTHER_GROUP,))
        assert _marked(connection) == []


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
