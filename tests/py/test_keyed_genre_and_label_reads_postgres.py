"""An album's genre pills read that album's rows only, however many other artists' tags are stored (real isolated
PostgreSQL)."""
from __future__ import annotations

from collections import Counter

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


def _more_tagged_artists(connection, first, last):
    """MusicBrainz artists number first to last, with five voted genres each."""
    connection.execute(
        "with artists as (insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at)"
        " select gen_random_uuid(), 'Artist ' || number, %s from generate_series(%s::int, %s::int) number"
        " returning mbid) insert into integration.musicbrainz_artist_tags"
        " (artist_mbid, tag_normalized, tag_name, vote_count, is_genre, provenance)"
        " select mbid, 'genre ' || tag, 'Genre ' || tag, tag, true, 'test' from artists, generate_series(1, 5) tag",
        (NOW, first, last))
    connection.execute("analyze integration.musicbrainz_artist_tags")


def _rows_read(connection, statement, params, *relations):
    """The rows the statement reads, of the named relations alone when some are named."""
    (plan,) = connection.execute("explain (analyze, format json) " + statement, params).fetchone().values()
    return sum(rows for rows, node in node_work(plan[0]["Plan"])
               if not relations or any(relation in node.split() for relation in relations))


def _node_rows(connection, statement, params):
    """The rows of each plan node, by the node's name: a failure names the nodes that differ between two sizes."""
    (plan,) = connection.execute("explain (analyze, format json) " + statement, params).fetchone().values()
    rows = Counter()
    for count, node in node_work(plan[0]["Plan"]):
        rows[node] += count
    return rows


def test_the_genre_read_looks_the_artists_tags_up_by_the_albums_own_artist():
    # The view ranks every artist's tags before one artist's are picked: an album's read never goes through it.
    assert "musicbrainz_artist_display_genres" not in browse._album_genre_sql("1")


def test_a_page_looks_each_artists_musicbrainz_row_up_by_the_artists_own_key():
    """Joined on a key of two outer-joined rows, the planner hashed or merged every stored artist (1,052 rows read
    at 1,000 artists, 4,007 at 4,000) for a page of fifty."""
    statement = " ".join(browse._root_gallery_page_rows_sql().split())
    assert "join integration.musicbrainz_artists musicbrainz_artist" not in statement
    assert ("left join lateral ( select keyed.* from integration.musicbrainz_artists keyed where keyed.mbid = "
            "coalesce(artist_match.artist_mbid, artist_group.artist_mbid) offset 0 ) musicbrainz_artist on true"
            ) in statement


def test_live_an_albums_genre_reads_its_own_artists_tags_however_many_artists_have_tags(library):
    setup_url, _ids, albums = library
    statement = f"select {browse._album_genre_sql('%(album_id)s::bigint')}"
    read = {}
    with isolatedPostgres._connect(setup_url) as connection:
        _tag(connection, AMBER, ("Slow Rock", 3), ("Folk", 7), ("Blues", 7))
        _tag(connection, OTHER, ("Unvoted", 0), ("Rejected", -2))
        for first, last in ((1, SMALL), (SMALL + 1, LARGE)):
            _more_tagged_artists(connection, first, last)
            read[last] = _rows_read(connection, statement, {"album_id": albums["cedar"]})
            shown = {key: connection.execute(statement, {"album_id": album}).fetchone()["album_genres"]
                     for key, album in albums.items()}
            # The most votes, then the name; an artist without a match has none.
            assert shown == {"cedar": ["Blues"], "harbor": ["Blues"], "else": ["Unvoted"], "none": None}
            # The names the view, which the artist's own pages read, puts first.
            first = {str(row["artist_mbid"]): row["tag_name"] for row in connection.execute(
                "select artist_mbid, tag_name from integration.musicbrainz_artist_display_genres"
                " where display_rank = 1 and artist_mbid = any(%s::uuid[])", ([AMBER, OTHER],)).fetchall()}
            assert first == {AMBER: "Blues", OTHER: "Unvoted"}
    assert read[LARGE] == read[SMALL], read


def test_live_a_page_of_albums_without_a_release_reads_as_much_at_many_artists_as_at_few(library):
    """Fifty albums of fifty matched artists, none with a release: each card's genre is its artist's first."""
    setup_url, _ids, _albums = library
    params = browse._root_sidebar_params(browse._root_sidebar_view_state({}))
    read = {}
    with isolatedPostgres._connect(setup_url) as connection:
        page = [row["id"] for row in connection.execute(
            """with artists as (
                 insert into library.local_artists (library_id, artist_key, name)
                 select distinct library_id, 'page ' || number, 'Page ' || number
                 from library.local_albums cross join generate_series(1, 50) number
                 returning library_id, id, name
               ), remote as (
                 insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at)
                 select gen_random_uuid(), name, %(now)s from artists returning mbid, canonical_name
               ), tags as (
                 insert into integration.musicbrainz_artist_tags
                   (artist_mbid, tag_normalized, tag_name, vote_count, is_genre, provenance)
                 select mbid, 'genre ' || tag, 'Genre ' || tag, tag, true, 'test'
                 from remote cross join generate_series(1, 5) tag
               ), matches as (
                 insert into library.local_artist_musicbrainz_matches
                   (library_id, local_artist_id, artist_mbid, state, decision_source, confidence, evidence_summary)
                 select artists.library_id, artists.id, remote.mbid, 'matched', 'automatic', 1, 'ok'
                 from artists join remote on remote.canonical_name = artists.name
               ), albums as (
                 insert into library.local_albums (library_id, artist_id, album_key, title, release_year, metadata)
                 select library_id, id, 'page-' || id, name, 1993, '{}'::jsonb from artists
                 returning library_id, id, artist_id
               ), owners as (
                 insert into library.local_album_featured_artists (library_id, album_id, artist_id, featured_kind)
                 select library_id, id, artist_id, 'owner' from albums
               )
               select id from albums order by id""", {"now": NOW}).fetchall()]
        for table in ("library.local_artists", "library.local_albums", "library.local_album_featured_artists",
                      "library.local_artist_musicbrainz_matches"):
            connection.execute(f"analyze {table}")
        connection.commit()
        for first, last in ((1, SMALL), (SMALL + 1, LARGE)):
            _more_tagged_artists(connection, first, last)
            connection.commit()
            browse._plan_keyed_reads(connection)  # as the page's own transaction starts
            given = {**params, "gallery_album_ids": page}
            rows = connection.execute(browse._root_gallery_page_rows_sql(), given).fetchall()
            assert [row["album_genres"] for row in rows] == [["Genre 5"]] * 50
            read[last] = _node_rows(connection, browse._root_gallery_page_rows_sql(), given)
            connection.rollback()
    grown = {node: (read[SMALL][node], read[LARGE][node])
             for node in read[SMALL] | read[LARGE] if read[SMALL][node] != read[LARGE][node]}
    assert not grown, grown
