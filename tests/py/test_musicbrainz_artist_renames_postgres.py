"""A confirmed artist rename (0443) on a real isolated Postgres: each change marks every album of its local artist
for the corrections refresh, decided or not, and no other artist's."""
from __future__ import annotations

from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_release_identity_postgres import AMBER, NOW, _seed


def _marked(connection):
    return {row["album_key"] for row in connection.execute(
        "select albums.album_key from library.musicbrainz_correction_refresh_marks marks"
        " join library.local_albums albums on albums.id = marks.album_id").fetchall()}


def _rename(connection, ids, credit="Amberline Collective"):
    connection.execute(
        "insert into library.local_artist_musicbrainz_renames (library_id, local_artist_id, local_name, credit_name,"
        " artist_mbid, confirmed_by_album_key, matcher_version, observed_at)"
        " select library_id, id, name, %s, %s, 'rel-cedar', 5, %s from library.local_artists where id = %s"
        " on conflict (library_id, local_artist_id) do update set credit_name = excluded.credit_name",
        (credit, AMBER, NOW, ids["amber"]))


def test_each_change_of_a_rename_marks_every_album_of_its_artist_and_no_other(monkeypatch):
    setup_url, _repository, ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        _rename(connection, ids)
        # Neither album is decided in this fixture: the rename reaches undecided albums too.
        assert _marked(connection) == {"rel-cedar", "rel-harbor"}

        for change in (lambda: _rename(connection, ids, credit="Amberline Ensemble"),
                       lambda: connection.execute("delete from library.local_artist_musicbrainz_renames")):
            connection.execute("delete from library.musicbrainz_correction_refresh_marks")
            change()
            assert _marked(connection) == {"rel-cedar", "rel-harbor"}


def test_a_rename_written_again_unchanged_marks_nothing(monkeypatch):
    setup_url, _repository, ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _rename(connection, ids)
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        _rename(connection, ids)
        assert _marked(connection) == set()
