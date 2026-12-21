"""A local artist renamed to its MusicBrainz name, stored per artist on real isolated PostgreSQL (0443).

One of the artist's albums decided to a release credited to the artist by its initials gives the rename;
a later lookup that finds it no longer holds drops the row, and one that cannot ask leaves it. Recorded
outcomes only: nothing calls MusicBrainz.
"""
from __future__ import annotations

from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_album_flags_postgres import _run
from tests.py.test_musicbrainz_release_identity_postgres import _outcome, _seed

MBID = "00000000-0000-4000-8000-0000000000e1"


def _renaming(rename, *, absent=False):
    def outcome(context):
        result = _outcome(context)
        if context.get("local_name") == "Amberline" and not absent:
            cedar = next(album["id"] for album in context["albums"] if album["title"] == "Amber Cedar")
            result["artist_rename"] = rename and {**rename, "confirmed_by_album_id": cedar}
        return result
    return outcome


def _renames(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        return [(row["local_name"], row["credit_name"], row["artist_mbid"], row["confirmed_by_album_key"])
                for row in connection.execute(
                    "select local_name, credit_name, artist_mbid::text, confirmed_by_album_key"
                    " from library.local_artist_musicbrainz_renames").fetchall()]


def _listed(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        return sorted(row["album_key"] for row in connection.execute(
            "select album_key from library.local_album_musicbrainz_artist_renames").fetchall())


def test_a_rename_lists_the_artists_albums_but_one_already_tagged_with_the_credited_name(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    rename = {"local_name": "Amberline", "credit_name": "Amber Line Ensemble", "artist_mbid": MBID}
    _run(monkeypatch, repository, ids, _renaming(rename))
    assert _listed(setup_url) == ["rel-cedar", "rel-harbor"]
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_albums set metadata = jsonb_set(coalesce(metadata, '{}'), '{album_artist}',"
                           " '\"Amber Line Ensemble\"') where album_key = 'rel-harbor'")
    _run(monkeypatch, repository, ids, _renaming(rename))
    assert _listed(setup_url) == ["rel-cedar"], "an album already under the credited name leaves the list"
    _run(monkeypatch, repository, ids, _renaming(None))
    assert _listed(setup_url) == []


def test_a_rename_is_stored_per_artist_kept_without_an_answer_and_dropped_once_it_no_longer_holds(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    rename = {"local_name": "Amberline", "credit_name": "Amber Line Ensemble", "artist_mbid": MBID}
    _run(monkeypatch, repository, ids, _renaming(rename))
    assert _renames(setup_url) == [("Amberline", "Amber Line Ensemble", MBID, "rel-cedar")]
    _run(monkeypatch, repository, ids, _renaming(rename, absent=True))
    assert len(_renames(setup_url)) == 1, "not asked this time: the row stays"
    _run(monkeypatch, repository, ids, _renaming(None))
    assert _renames(setup_url) == []
