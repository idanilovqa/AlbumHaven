"""Album ratings kept in file tags against real Postgres: a rating a tag gave follows a later change of the tag,
and one set or cleared in the app never does. The test owns one album of the local owner's library, and makes
that owner and library when the database has none."""
from __future__ import annotations

import uuid

import pytest

from music_app.services.album_ratings_postgres import PostgresAlbumRatingsService
from tests.e2e.support import isolatedPostgres
from tests.py.test_background_jobs_postgres import _dedicated_database_urls_or_skip, connect, runtime_url  # noqa: F401


@pytest.fixture
def album(runtime_url, monkeypatch):  # noqa: F811
    setup_url, _runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    key = f"tag-rating-{uuid.uuid4().hex}"
    made_account_id = made_library_id = None
    with isolatedPostgres._connect(setup_url) as connection:
        owner = connection.execute(
            "select account_id from app.bootstrap_owners where owner_key = 'local-bootstrap-owner'").fetchone()
        if owner is None:
            made_account_id = connection.execute(
                "insert into app.accounts (display_name, username_display, username_normalized, contact_email, "
                "contact_email_normalized) values (%s, %s, %s, %s, %s) returning id",
                (key, key, key, f"{key}@example.test", f"{key}@example.test")).fetchone()["id"]
            connection.execute("insert into app.bootstrap_owners (account_id, owner_key) values (%s, %s)",
                               (made_account_id, "local-bootstrap-owner"))
        account_id = made_account_id or owner["account_id"]
        library = connection.execute(
            "select id from library.libraries where owner_account_id = %s and name = 'Local Library' "
            "and library_kind = 'local'", (account_id,)).fetchone()
        if library is None:
            library = connection.execute(
                "insert into library.libraries (owner_account_id, name, library_kind) "
                "values (%s, 'Local Library', 'local') returning id", (account_id,)).fetchone()
            made_library_id = library["id"]
        artist_id = connection.execute(
            "insert into library.local_artists (library_id, artist_key, name) values (%s, %s, %s) returning id",
            (library["id"], key, key)).fetchone()["id"]
        connection.execute(
            "insert into library.local_albums (library_id, artist_id, album_key, title) values (%s, %s, %s, %s)",
            (library["id"], artist_id, key, key))
        connection.commit()
    yield key
    with isolatedPostgres._connect(setup_url) as connection:
        for table in ("app.album_disc_ratings", "app.album_ratings", "library.local_albums"):
            connection.execute(f"delete from {table} where album_key = %s", (key,))
        connection.execute("delete from library.local_artists where artist_key = %s", (key,))
        if made_library_id is not None:
            connection.execute("delete from library.libraries where id = %s", (made_library_id,))
        if made_account_id is not None:
            connection.execute("delete from app.bootstrap_owners where account_id = %s", (made_account_id,))
            connection.execute("delete from app.accounts where id = %s", (made_account_id,))
        connection.commit()


def test_a_tag_rating_follows_the_tag_until_the_rating_is_set_in_the_app(album, connect, runtime_url):  # noqa: F811
    service = PostgresAlbumRatingsService({"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url})

    def scan(rating: int) -> dict[str, int]:
        with connect() as connection:
            counts = service.seed_missing_album_ratings_in_transaction(
                connection, [{"album_key": album, "tag_album_rating": rating}], source="file_tag_scan")
            discs = service.seed_missing_album_disc_ratings_in_transaction(
                connection, [{"album_key": album, "disc_key": "2", "rating": rating}], source="file_tag_scan")
            connection.commit()
        assert counts == discs
        return counts

    def stored() -> list[tuple[int, str]]:
        with connect() as connection:
            return [(row["rating"], row["provenance"]) for row in connection.execute(
                """select rating, provenance from app.album_ratings where album_key = %(key)s
                   union all select rating, provenance from app.album_disc_ratings where album_key = %(key)s""",
                {"key": album})]

    assert scan(7) == {"created": 1, "authority_skipped": 0, "failed": 0}
    assert scan(7) == {"created": 0, "authority_skipped": 1, "failed": 0}
    assert scan(9) == {"created": 1, "authority_skipped": 0, "failed": 0}
    assert stored() == [(9, "file_tag_scan")] * 2

    with connect() as connection:
        for table in ("app.album_ratings", "app.album_disc_ratings"):
            connection.execute(f"update {table} set rating = 4, provenance = 'user' where album_key = %s", (album,))
        connection.commit()
    assert scan(10) == {"created": 0, "authority_skipped": 1, "failed": 0}
    assert stored() == [(4, "user")] * 2
