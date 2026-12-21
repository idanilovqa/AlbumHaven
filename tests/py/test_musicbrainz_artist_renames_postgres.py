"""A confirmed artist rename (0443) on a real isolated Postgres: the albums its decision lists are marked for the
corrections refresh on each change, and no album it leaves off."""
from __future__ import annotations

from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_release_identity_postgres import AMBER, NOW, _seed


def _marked(connection):
    return {row["album_key"] for row in connection.execute(
        "select albums.album_key from library.musicbrainz_correction_refresh_marks marks"
        " join library.local_albums albums on albums.id = marks.album_id").fetchall()}


def _clear(connection):
    connection.execute("delete from library.musicbrainz_correction_refresh_marks")


def _rename(connection, ids, credit="Amberline Collective"):
    connection.execute(
        "insert into library.local_artist_musicbrainz_renames (library_id, local_artist_id, local_name, credit_name,"
        " artist_mbid, confirmed_by_album_key, matcher_version, observed_at)"
        " select library_id, id, name, %s, %s, 'rel-cedar', 5, %s from library.local_artists where id = %s"
        " on conflict (library_id, local_artist_id) do update set credit_name = excluded.credit_name"
        " where local_artist_musicbrainz_renames.credit_name is distinct from excluded.credit_name",
        (credit, AMBER, NOW, ids["amber"]))


def _list(connection, ids, *album_keys):
    connection.execute(
        "insert into library.local_album_musicbrainz_artist_renames (library_id, album_key, local_artist_id)"
        " select library_id, key, id from library.local_artists, unnest(%s::text[]) key where id = %s"
        " on conflict do nothing", (list(album_keys), ids["amber"]))


def test_each_change_marks_the_albums_the_rename_lists_and_none_it_leaves_off(monkeypatch):
    setup_url, _repository, ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _clear(connection)
        _rename(connection, ids)
        assert _marked(connection) == set()  # nothing listed yet
        # rel-harbor is the artist's album the decision leaves off.
        _list(connection, ids, "rel-cedar")
        assert _marked(connection) == {"rel-cedar"}

        for change in (lambda: _rename(connection, ids, credit="Amberline Ensemble"),
                       lambda: connection.execute("delete from library.local_artist_musicbrainz_renames")):
            _clear(connection)
            change()
            assert _marked(connection) == {"rel-cedar"}


def test_a_rename_written_again_unchanged_marks_nothing(monkeypatch):
    setup_url, _repository, ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _rename(connection, ids)
        _list(connection, ids, "rel-cedar")
        _clear(connection)
        _rename(connection, ids)
        _list(connection, ids, "rel-cedar")
        assert _marked(connection) == set()
