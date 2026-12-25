"""A gallery statement without the blocks its page does not need answers the same rows as the whole statement, on
real isolated PostgreSQL: a matched artist, a name split per album, a collaboration, a Discogs stand-in and an artist
with none of them. Nothing calls MusicBrainz or Discogs."""
from __future__ import annotations

import pytest
from psycopg.types.json import Jsonb

from music_app.services import library_browse_postgres as browse
from music_app.services import musicbrainz_correction_display as display
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_release_identity_postgres import AMBER, NOW, OTHER, _seed

# Each artist's one album, and the facts its page needs.
FACTS = {"cedar": set(), "else": {"split"}, "none": {"collaboration"}, "stand-in": {"discogs"}, "plain": set()}
ARTISTS = {"cedar": "rel-amber", "else": "rel-other", "none": "rel-unmatched", "stand-in": "rel-stand-in",
           "plain": "rel-plain"}


def _library(monkeypatch):
    setup_url, _repository, ids, albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums where id = %s",
                                        (albums["cedar"],)).fetchone()["library_id"]
        for key in ("stand-in", "plain"):
            ids[key] = connection.execute(
                "insert into library.local_artists (library_id, artist_key, name) values (%s, %s, %s) returning id",
                (library_id, f"rel-{key}", f"Fictional {key}")).fetchone()["id"]
            albums[key] = connection.execute(
                "insert into library.local_albums (library_id, artist_id, album_key, title, release_year, metadata)"
                " values (%s, %s, %s, %s, 2001, '{}'::jsonb) returning id",
                (library_id, ids[key], f"rel-{key}", f"Album {key}")).fetchone()["id"]
            connection.execute(
                "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
                " track_number, duration_seconds) values (%s, %s, %s, %s, 'Song', 1, 1, 200)",
                (library_id, albums[key], ids[key], f"rel-{key}-1"))
        root_id = connection.execute(
            "insert into library.library_roots (library_id, root_path, root_kind, is_active)"
            " values (%s, '/facts-root', 'main_library', true) returning id", (library_id,)).fetchone()["id"]
        connection.execute(
            "insert into library.local_track_files (track_id, library_root_id, private_path, metadata)"
            " select id, %s, '/facts-root/' || track_key || '.flac', %s from library.local_tracks",
            (root_id, Jsonb({"scan_cache": {"stale": False}})))
        connection.execute(
            "insert into library.local_album_featured_artists (library_id, album_id, artist_id, featured_kind)"
            " select library_id, id, artist_id, 'owner' from library.local_albums on conflict do nothing")
        connection.execute(
            "update library.local_artist_musicbrainz_matches set state = 'per_album', artist_mbid = null"
            " where local_artist_id = %s", (ids["other"],))
        connection.execute(
            "insert into library.local_album_artist_identities (library_id, album_key, artist_mbid, matcher_version)"
            " values (%s, 'rel-else', %s, 4)", (library_id, OTHER))
        connection.execute(
            "insert into library.local_artist_musicbrainz_matches (library_id, local_artist_id, state, decision_source,"
            " evidence_summary) values (%s, %s, 'collaboration', 'automatic', 'test')", (library_id, ids["unmatched"]))
        connection.execute(
            "insert into library.local_artist_musicbrainz_collaborations (library_id, local_artist_id, credit,"
            " album_evidence, status, matched_at) values (%s, %s, %s, '[]'::jsonb, 'auto', %s)",
            (library_id, ids["unmatched"], Jsonb([
                {"artist_mbid": AMBER, "name": "Amberline", "artist_name": "Amberline", "join_phrase": " & "},
                {"artist_mbid": OTHER, "name": "Other", "artist_name": "Other", "join_phrase": ""}]), NOW))
        connection.execute("insert into integration.discogs_artists (id, name, refreshed_at) values (77, 'Stand', %s)",
                           (NOW,))
        connection.execute(
            "insert into library.local_artist_discogs_identities (library_id, local_artist_id, state,"
            " discogs_artist_id, observed_at) values (%s, %s, 'found', 77, %s)", (library_id, ids["stand-in"], NOW))
        connection.commit()
    return setup_url, albums


@pytest.mark.parametrize("album", FACTS)
def test_live_a_page_answers_the_same_rows_without_the_blocks_it_does_not_need(monkeypatch, album):
    setup_url, albums = _library(monkeypatch)
    view = browse._root_sidebar_params(browse._root_sidebar_view_state({}))
    page = {**view, "gallery_album_ids": [albums[album]], "artist_keys": [ARTISTS[album]]}
    with isolatedPostgres._connect(setup_url) as connection:
        facts = browse._page_artist_facts(connection, album_ids=[albums[album]])
        assert facts == FACTS[album]
        assert browse._page_artist_facts(connection, artist_keys=[ARTISTS[album]]) == facts
        for build in (browse._root_gallery_page_rows_sql,
                      lambda **options: browse._root_gallery_page_rows_sql(named_artists=True, **options),
                      browse._selected_artist_sql, browse._selected_artist_preview_sql, browse._artist_preview_rows_sql):
            whole = connection.execute(build(), page).fetchall()
            assert whole, "the album is shown"
            assert connection.execute(build(facts=facts), page).fetchall() == whole


def test_live_a_page_of_every_artist_needs_every_block(monkeypatch):
    setup_url, albums = _library(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        assert browse._page_artist_facts(connection, album_ids=list(albums.values())) == browse._ARTIST_FACTS


def _index_conditions(plan):
    found = [plan["Index Cond"]] if plan.get("Relation Name") == "local_albums" and "Index Cond" in plan else []
    return found + [condition for child in plan.get("Plans", []) for condition in _index_conditions(child)]


def test_live_the_corrections_read_of_a_page_looks_its_albums_up_by_library_and_key(monkeypatch):
    """By key alone the index on (library_id, album_key) is read from end to end, one entry per album of the library."""
    setup_url, _albums = _library(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("set local enable_seqscan = off")
        ((plan,),) = [row.values() for row in connection.execute(
            "explain (format json) " + display._PAYLOAD_SQL, {"album_keys": ["rel-cedar", "rel-else"]}).fetchall()]
        conditions = _index_conditions(plan[0]["Plan"])
        assert any("library_id" in condition and "album_key" in condition for condition in conditions), conditions
