"""A gallery statement with its artists' facts filled in answers the same rows as the statement with every block, on
real isolated PostgreSQL: a matched artist, a name split per album, a collaboration, a Discogs stand-in and an artist
with none of them. Nothing calls MusicBrainz or Discogs."""
from __future__ import annotations

from functools import partial

import pytest
from psycopg.types.json import Jsonb

from music_app.services import library_browse_postgres as browse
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


@pytest.mark.parametrize("shown", [*([album] for album in FACTS), list(FACTS)], ids=lambda shown: "+".join(shown))
def test_live_a_page_answers_the_same_rows_as_the_statement_with_every_block(monkeypatch, shown):
    setup_url, albums = _library(monkeypatch)
    view = browse._root_sidebar_params(browse._root_sidebar_view_state({}))
    ids, keys = [albums[album] for album in shown], [ARTISTS[album] for album in shown]
    page = {**view, "gallery_album_ids": ids, "artist_keys": keys, "artist_names": keys}
    needed = set().union(*(FACTS[album] for album in shown))
    with isolatedPostgres._connect(setup_url) as connection:
        for build, named in (
                (browse._root_gallery_page_rows_sql, {"album_ids": ids}),
                (partial(browse._root_gallery_page_rows_sql, named_artists=True), {"album_ids": ids}),
                (browse._selected_artist_sql, {"artist_keys": keys}),
                (browse._selected_artist_preview_sql, {"artist_keys": keys}),
                (browse._artist_preview_rows_sql, {"artist_keys": keys})):
            whole = connection.execute(build(), page).fetchall()
            assert set(ids) <= {row["album_id"] for row in whole}, "every album is shown (an artist's others beside it)"
            assert browse._rows_with_artist_facts(connection, build, page, **named) == whole
            assert any(row["artist_group_label"] for row in whole) == ("split" in needed)
            assert any(row["artist_collaboration"] for row in whole) == ("collaboration" in needed)
            assert {row["artist_discogs_identity_id"] for row in whole} - {None} == ({77} if "discogs" in needed else set())
