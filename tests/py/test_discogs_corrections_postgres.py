"""Discogs-only albums in the Edits Queue on real isolated PostgreSQL (owner, 2026-12-14): an album
MusicBrainz has no release for, matched to a Discogs release, proposes tag fixes from it on the same
path as a MusicBrainz release, labelled Discogs. MusicBrainz wins wherever it has a release.
"""
from __future__ import annotations

import json

from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_corrections_postgres import _corrections
from tests.py.test_musicbrainz_release_identity_postgres import NOW

DISCOGS = 4401


def _store_discogs(connection, release_id, title, artist, titles):
    connection.execute(
        "insert into integration.discogs_releases (id, title, tracks, artists, refreshed_at) values (%s, %s, %s, %s, %s)"
        " on conflict (id) do update set title = excluded.title, tracks = excluded.tracks,"
        " artists = excluded.artists, refreshed_at = excluded.refreshed_at",
        (release_id, title, json.dumps([{"position": str(index), "disc": 1, "title": song, "length": 200000,
                                         "artists": [], "section": None}
                                        for index, song in enumerate(titles, start=1)]),
         json.dumps([{"id": 77, "name": artist, "anv": None, "join": ""}]), NOW))


def _artist_fallback(connection, album_key, release_id):
    connection.execute(
        "insert into library.local_album_discogs_releases (library_id, album_key, discogs_release_id, observed_at)"
        " select library_id, album_key, %s, %s from library.local_albums where album_key = %s",
        (release_id, NOW, album_key))


def _lookup(connection, album_key, release_id):
    connection.execute(
        "insert into library.local_album_discogs_lookups (library_id, album_key, state, discogs_release_id,"
        " searched_signature, observed_at)"
        " select library_id, album_key, 'found', %s, 'sig', %s from library.local_albums where album_key = %s",
        (release_id, NOW, album_key))


def _stored(setup_url, album_key):
    with isolatedPostgres._connect(setup_url) as connection:
        return connection.execute(
            "select source, discogs_release_id, release_mbid::text from library.local_album_musicbrainz_corrections"
            " where album_key = %s", (album_key,)).fetchone()


def _changes(repository, album_key):
    return {(row["field"], row["proposed_value"], row["mode"], row["source"])
            for row in repository.album_rows(album_key=album_key)}


def test_an_album_only_discogs_knows_proposes_its_fixes_from_discogs(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _store_discogs(connection, DISCOGS, "Nothing At All", "Nobody Else", ["Song 1", "Song 2"])
        _artist_fallback(connection, "rel-none", DISCOGS)

    repository.refresh(observed_at=NOW)

    assert dict(_stored(setup_url, "rel-none")) == {"source": "discogs", "discogs_release_id": DISCOGS,
                                                     "release_mbid": None}
    assert _changes(repository, "rel-none") == {
        ("album", "Nothing At All", "review", "discogs"), ("album_artist", "Nobody Else", "review", "discogs"),
        ("artist", "Nobody Else", "review", "discogs")}


def test_an_album_discogs_found_for_it_alone_is_compared_the_same_way(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _store_discogs(connection, DISCOGS, "Nothing At All", "Nobody", ["Song 1", "Song 2"])
        _lookup(connection, "rel-none", DISCOGS)

    repository.refresh(observed_at=NOW)

    assert _changes(repository, "rel-none") == {("album", "Nothing At All", "review", "discogs")}


def test_musicbrainz_wins_where_both_have_a_release(monkeypatch):
    # Orchestrator, 2026-12-14: Discogs is read only where MusicBrainz has no release.
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _store_discogs(connection, DISCOGS, "A Discogs Title", "Someone Else", ["Other 1", "Other 2"])
        _artist_fallback(connection, "rel-cedar", DISCOGS)
        _lookup(connection, "rel-else", DISCOGS)  # a MusicBrainz release group: MusicBrainz still wins

    repository.refresh(observed_at=NOW)

    assert dict(_stored(setup_url, "rel-cedar"))["source"] == "musicbrainz"
    assert {source for *_change, source in _changes(repository, "rel-cedar")} == {"musicbrainz"}
    assert not {proposed for _field, proposed, *_rest in _changes(repository, "rel-cedar")} & {
        "A Discogs Title", "Someone Else", "Other 1", "Other 2"}
    assert _stored(setup_url, "rel-else") is None


def test_a_changed_discogs_release_is_compared_again(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _store_discogs(connection, DISCOGS, "Nothing At All", "Nobody", ["Song 1", "Song 2"])
        _artist_fallback(connection, "rel-none", DISCOGS)
    repository.refresh(observed_at=NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        _store_discogs(connection, DISCOGS, "Nothing Whatsoever", "Nobody", ["Song 1", "Song 2"])

    repository.refresh(observed_at=NOW)

    assert _changes(repository, "rel-none") == {("album", "Nothing Whatsoever", "review", "discogs")}
    # Losing its Discogs release leaves the album with nothing to compare.
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.local_album_discogs_releases where album_key = 'rel-none'")
    repository.refresh(observed_at=NOW)
    assert _stored(setup_url, "rel-none") is None


def test_discogs_wins_where_mbid_info_found_the_musicbrainz_tracklist_malformed(monkeypatch):
    # Owner, 2026-12-15: a MusicBrainz release whose tracklist is malformed (a heading as track 1, every position
    # 1, no lengths) proposes nothing; where MBID Info matched a Discogs release, that release's fixes are proposed.
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _store_discogs(connection, DISCOGS, "A Discogs Title", "Amberline", ["Don't Wander", "Song 2"])
        _artist_fallback(connection, "rel-cedar", DISCOGS)
    repository.refresh(observed_at=NOW)
    assert dict(_stored(setup_url, "rel-cedar"))["source"] == "musicbrainz"

    # MBID Info marks the decision afterwards: the album is compared again, from Discogs.
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_album_musicbrainz_releases set signals = array_append(signals,"
                           " 'musicbrainz_tracklist_malformed') where album_key = 'rel-cedar'")
    repository.refresh(observed_at=NOW)

    assert dict(_stored(setup_url, "rel-cedar")) == {"source": "discogs", "discogs_release_id": DISCOGS,
                                                      "release_mbid": None}
    assert {(field, source) for field, _proposed, _mode, source in _changes(repository, "rel-cedar")} == {
        ("album", "discogs"), ("title", "discogs")}
