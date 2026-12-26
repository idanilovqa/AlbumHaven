"""An album's genre pills and its Problematic Files labels read that album's rows only, however many other artists'
tags or other albums' corrections are stored (real isolated PostgreSQL)."""
from __future__ import annotations

import pytest

from music_app.services import library_browse_postgres as browse
from music_app.services import musicbrainz_problem_labels as labels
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


def test_album_details_work_an_albums_genres_out_once_not_for_each_song():
    statement = " ".join(browse._album_detail_sql().split())
    read, rows = statement.split("coalesce( nullif(library.local_albums.metadata ->> 'album_artist'", 1)
    assert read.count("as album_genres") == 1
    assert "genre_decision" not in rows
    assert "(select opened_album_genres.album_genres from opened_album_genres)" in rows


def test_live_album_details_read_an_albums_genres_once_for_all_its_songs(library):
    setup_url, _ids, _albums = library
    with isolatedPostgres._connect(setup_url) as connection:
        run = connection.execute
        _tag(connection, AMBER, ("Folk", 7))
        run("insert into library.library_roots (library_id, root_path, root_kind, is_active)"
            " select library_id, 'fixture-root', 'main_library', true from library.local_albums limit 1")
        run("insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
            " track_number, duration_seconds, metadata) select library_id, id, artist_id, 'rel-cedar-' || number,"
            " 'Song ' || number, 1, number, 200, '{}' from library.local_albums, generate_series(3, 12) number"
            " where album_key = 'rel-cedar'")
        run("insert into library.local_track_files (track_id, library_root_id, private_path, metadata)"
            " select id, (select max(id) from library.library_roots), 'fixture-root/' || track_key || '.flac',"
            " '{\"scan_cache\": {\"stale\": false, \"file_entry\": {}}}' from library.local_tracks")
        params = {"album_key": "rel-cedar"}
        rows = run(browse._album_detail_sql(), params).fetchall()
        assert [row["album_genres"] for row in rows] == [["Folk"]] * 12
        (plan,) = run("explain (analyze, format json) " + browse._album_detail_sql(), params).fetchone().values()
    loops, nodes = {}, [plan[0]["Plan"]]
    while nodes:
        node = nodes.pop()
        nodes.extend(node.get("Plans", ()))
        if node.get("Alias") in ("genre_decision", "genre_match"):
            loops[node["Alias"]] = node["Actual Loops"]
    assert loops == {"genre_decision": 1, "genre_match": 1}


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


def test_the_labels_statement_looks_its_artist_and_correction_up_by_the_albums_own_row():
    statement = " ".join(labels.album_labels_column(library_id="1", album_id="1").split())
    for table in ("local_artists artists", "local_album_musicbrainz_corrections stored"):
        assert f"left join library.{table}" not in statement, table


def test_live_an_albums_labels_read_its_own_correction_and_artist_whatever_join_the_planner_prefers(library):
    setup_url, ids, albums = library
    read = {}
    statement = ("select " + labels.album_labels_column(library_id="listed.library_id", album_id="listed.id")
                 + " as musicbrainz_labels from library.local_albums listed where listed.id = %(album_id)s")
    params = {"album_id": albums["cedar"], **labels.LABEL_PARAMETERS}
    correction = ("insert into library.local_album_musicbrainz_corrections (library_id, album_key, signature,"
                  " release_mbid, correction_count, auto_count, review_count, review_whole, computed_at)"
                  " select library_id, album_key, 'seen', gen_random_uuid(), 3, 1, 2, false, now()"
                  " from library.local_albums where album_key = any(%s)")
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(correction, (["rel-cedar"],))
        connection.execute(
            "insert into library.local_album_release_unlinks (library_id, album_key, unlinked_at)"
            " select library_id, album_key, now() from library.local_albums where album_key = 'rel-cedar'")
        for first, last in ((1, SMALL), (SMALL + 1, LARGE)):
            connection.execute(
                "with artists as (insert into library.local_artists (library_id, artist_key, name, metadata)"
                " select library_id, 'many-' || number, 'Many ' || number, '{}' from library.local_albums,"
                " generate_series(%s::int, %s::int) number where album_key = 'rel-cedar'"
                " returning id, library_id, artist_key) insert into library.local_albums"
                " (library_id, artist_id, album_key, title, metadata)"
                " select library_id, id, artist_key, 'Many', '{}' from artists", (first, last))
            connection.execute(correction, ([f"many-{number}" for number in range(first, last + 1)],))
            connection.execute("analyze library.local_album_musicbrainz_corrections, library.local_artists")
            for loops in ("on", "off"):
                connection.execute(f"set enable_nestloop = {loops}")
                read[last, loops] = _rows_read(connection, statement, params,
                                               "local_album_musicbrainz_corrections", "local_artists")
                shown = connection.execute(statement, params).fetchone()["musicbrainz_labels"]
                assert {key: shown[key] for key in ("local_artist_id", "artist_name", "correction_count", "auto_count",
                                                    "review_count", "review_whole")} == {
                    "local_artist_id": ids["amber"], "artist_name": "Amberline", "correction_count": 3,
                    "auto_count": 1, "review_count": 2, "review_whole": False}
    assert set(read.values()) == {2}, f"one correction and one artist: {read}"
