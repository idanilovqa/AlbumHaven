"""An album's genre pills read that album's rows only, however many other artists' tags are stored (real isolated
PostgreSQL)."""
from __future__ import annotations

import pytest

from music_app.services import library_browse_postgres as browse
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_release_identity_postgres import AMBER, NOW, OTHER, _seed
from tests.py.unanalyzed_plans import node_work

SMALL, LARGE = 1000, 4000


@pytest.fixture
def library(monkeypatch):
    setup_url, _repository, ids, albums = _seed(monkeypatch)
    try:
        yield setup_url, ids, albums
    finally:
        isolatedPostgres.reset_application_tables(setup_url)


def _tag(connection, artist, *tags):
    for name, votes in tags:
        connection.execute(
            "insert into integration.musicbrainz_artist_tags (artist_mbid, tag_normalized, tag_name, vote_count, is_genre,"
            " provenance) values (%s, %s, %s, %s, true, 'test')", (artist, name.lower(), name, votes))


def _rows_read(connection, statement, params, *relations):
    """The rows the statement reads, of the named relations alone when some are named."""
    (plan,) = connection.execute("explain (analyze, format json) " + statement, params).fetchone().values()
    return sum(rows for rows, node in node_work(plan[0]["Plan"])
               if not relations or any(relation in node.split() for relation in relations))


def test_the_genre_read_looks_the_artists_tags_up_by_the_albums_own_artist():
    # The view ranks every artist's tags unless one artist's are asked for: joined plainly, it is built whole.
    statement = " ".join(browse._album_genre_sql("1").split())
    assert " join integration.musicbrainz_artist_display_genres" not in statement


def test_live_an_albums_genre_reads_its_own_artists_tags_however_many_artists_have_tags(library):
    setup_url, _ids, albums = library
    statement = f"select {browse._album_genre_sql('%(album_id)s::bigint')}"
    read = {}
    with isolatedPostgres._connect(setup_url) as connection:
        _tag(connection, AMBER, ("Slow Rock", 3), ("Folk", 7), ("Blues", 7))
        _tag(connection, OTHER, ("Unvoted", 0))
        for first, last in ((1, SMALL), (SMALL + 1, LARGE)):
            connection.execute(
                "with artists as (insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at)"
                " select gen_random_uuid(), 'Artist ' || number, %s from generate_series(%s::int, %s::int) number"
                " returning mbid) insert into integration.musicbrainz_artist_tags"
                " (artist_mbid, tag_normalized, tag_name, vote_count, is_genre, provenance)"
                " select mbid, 'genre ' || tag, 'Genre ' || tag, tag, true, 'test' from artists, generate_series(1, 5) tag",
                (NOW, first, last))
            connection.execute("analyze integration.musicbrainz_artist_tags")
            read[last] = _rows_read(connection, statement, {"album_id": albums["cedar"]})
            shown = {key: connection.execute(statement, {"album_id": album}).fetchone()["album_genres"]
                     for key, album in albums.items()}
            # The most votes, then the name; an artist without a match has none.
            assert shown == {"cedar": ["Blues"], "harbor": ["Blues"], "else": ["Unvoted"], "none": None}
    assert read[LARGE] == read[SMALL], read
