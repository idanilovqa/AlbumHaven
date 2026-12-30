"""An album unlinked from MusicBrainz is matched again only as a suggestion, on real isolated PostgreSQL.

Edit Tags' Continue & Unlink (and a cleared MBID) removes the album's match and queues its look up. The look up may
find any release, the one just unlinked included, but no match is ever selected for the album automatically: what
it finds is stored as the album's suggestions (0427, the store MusicBrainz Info reads) until the user picks one.
Recorded outcomes only: nothing calls MusicBrainz.
"""
from __future__ import annotations

from datetime import timedelta

from music_app.services.musicbrainz_album_unlink import unlink
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_album_flags_postgres import _run
from tests.py.test_musicbrainz_release_identity_postgres import GROUP, NOW, RELEASE, _outcome, _seed


def _decision(setup_url, album_key):
    with isolatedPostgres._connect(setup_url) as connection:
        row = connection.execute("select state, release_mbid, decision_source"
                                 " from library.local_album_musicbrainz_releases where album_key = %s",
                                 (album_key,)).fetchone()
    return None if row is None else (row["state"], str(row["release_mbid"]), row["decision_source"])


def _suggestions(setup_url, album_key):
    with isolatedPostgres._connect(setup_url) as connection:
        return [(row["rank"], str(row["release_group_mbid"]), row["title_agrees"], row["tracks_agree"],
                 row["track_count"]) for row in connection.execute(
            "select rank, release_group_mbid, title_agrees, tracks_agree, track_count"
            " from library.local_album_musicbrainz_release_suggestions where album_key = %s order by rank",
            (album_key,)).fetchall()]


def _unlink(setup_url, album_key):
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums where album_key = %s",
                                        (album_key,)).fetchone()["library_id"]
        assert unlink(connection, library_id, album_key, None, NOW)
        connection.commit()


def test_an_unlinked_album_found_again_is_suggested_never_matched(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    _run(monkeypatch, repository, ids, _outcome)
    assert _decision(setup_url, "rel-cedar") == ("release", RELEASE, "automatic")

    _unlink(setup_url, "rel-cedar")
    _run(monkeypatch, repository, ids, _outcome, at=NOW + timedelta(days=1))

    assert _decision(setup_url, "rel-cedar") is None, "no match is selected automatically after an unlink"
    # The title agrees; the one paired track of the album's one compared track agrees.
    assert _suggestions(setup_url, "rel-cedar") == [(1, GROUP, True, 1, 1)]

    # The next look up finds the same release: it stays one suggestion.
    _run(monkeypatch, repository, ids, _outcome, at=NOW + timedelta(days=2))
    assert _decision(setup_url, "rel-cedar") is None
    assert _suggestions(setup_url, "rel-cedar") == [(1, GROUP, True, 1, 1)]
    # The other albums of the band are decided as before.
    assert _decision(setup_url, "rel-harbor") is not None


def test_an_unlinked_album_keeps_no_song_sets_of_a_release_it_was_only_suggested(monkeypatch):
    from music_app.services.album_local_extras import album_leftovers

    setup_url, repository, ids, albums = _seed(monkeypatch)
    _run(monkeypatch, repository, ids, _outcome)
    _unlink(setup_url, "rel-cedar")
    with isolatedPostgres._connect(setup_url) as connection:
        library_id, track_ids = None, []
        for row in connection.execute("select library_id, id from library.local_tracks where album_id = %s order by id",
                                      (albums["cedar"],)):
            library_id, track_ids = row["library_id"], [*track_ids, row["id"]]

    def with_leftovers(context):
        result = _outcome(context)
        for album in result["albums"]:
            if album["state"] == "release":
                album["leftovers"] = [{"folder": "Amber Cedar/Bonus", "outcome": "none", "track_ids": track_ids[1:],
                                       "signals": [], "diagnostic": None}]
        return result

    _run(monkeypatch, repository, ids, with_leftovers, at=NOW + timedelta(days=1))

    with isolatedPostgres._connect(setup_url) as connection:
        stored = album_leftovers(connection, library_id, ["rel-cedar", "rel-harbor"])
    assert "rel-cedar" not in stored


def test_part_of_an_edition_in_another_order_keeps_its_group_and_is_suggested_until_decided(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)

    def reordered(context):
        result = _outcome(context)
        for album in result["albums"]:
            if album["local_title"] == "Amber Cedar":
                album.update({"state": "release_group", "release_group_mbid": GROUP, "release_mbid": None,
                              "signals": ["durations", "reordered_tracks", "track_list"], "diagnostic": None,
                              "edition": None,
                              "suggestion": {"release_group_mbid": GROUP, "title_agreement": "exact"}})
        return result

    _run(monkeypatch, repository, ids, reordered)
    # The album keeps its release group; the edition is suggested for the user to decide.
    assert _decision(setup_url, "rel-cedar")[0] == "release_group"
    # The title agrees; no track is paired in order; the album compares one track.
    assert _suggestions(setup_url, "rel-cedar") == [(1, GROUP, True, 0, 1)]

    # Decided on a later look up: the suggestion ends.
    _run(monkeypatch, repository, ids, _outcome, at=NOW + timedelta(days=1))
    assert _decision(setup_url, "rel-cedar") == ("release", RELEASE, "automatic")
    assert _suggestions(setup_url, "rel-cedar") == []


SECOND = "0e2e0975-0000-4000-8000-000000000002"


def _undecided(context):
    """Harbor Field is left undecided between two release groups."""
    result = _outcome(context)
    for album in result["albums"]:
        if album["local_title"] == "Harbor Field":
            album.update(local_track_count=9, candidates=[
                {"release_group": {"id": GROUP, "title": "Another Name", "first_release_date": "1999"},
                 "title_agreement": "exact", "year": 1999, "artist_name": "Amberline", "tracks_agree": 7,
                 "release_track_count": 10},
                {"release_group": {"id": SECOND, "title": "Harbor Fields", "first_release_date": None},
                 "title_agreement": "partial", "year": 2004, "artist_name": None, "tracks_agree": None,
                 "release_track_count": None}])
    return result


def _candidates(setup_url, album_key="rel-harbor"):
    with isolatedPostgres._connect(setup_url) as connection:
        return [tuple(row.values()) for row in connection.execute(
            "select suggestions.rank, release_group_mbid::text as mbid, groups.title, title_agrees, tracks_agree,"
            " track_count, artist_name, release_track_count, release_year"
            " from library.local_album_musicbrainz_release_suggestions suggestions"
            " join integration.musicbrainz_release_groups groups on groups.mbid = release_group_mbid"
            " where album_key = %s order by suggestions.rank", (album_key,)).fetchall()]


def test_an_undecided_albums_candidates_are_stored_with_its_verdict_and_go_once_it_has_none(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    _run(monkeypatch, repository, ids, _undecided)

    assert _decision(setup_url, "rel-harbor")[0] == "unresolved", "a candidate decides nothing"
    assert _candidates(setup_url) == [
        # The release group another album of the band is decided to keeps what its own look-up stored.
        (1, GROUP, "Amber Cedar", True, 7, 9, "Amberline", 10, 1999),
        (2, SECOND, "Harbor Fields", False, None, 9, None, None, 2004)]
    assert _candidates(setup_url, "rel-cedar") == [], "a decided album has none"

    _run(monkeypatch, repository, ids, _outcome, at=NOW + timedelta(days=1))
    assert _candidates(setup_url) == []


def test_a_release_the_user_refused_is_no_candidate(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    _run(monkeypatch, repository, ids, _undecided)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into library.local_album_release_unlinks (library_id, album_key, unlinked_release_group_mbid,"
            " unlinked_at, only_this_release) select library_id, album_key, %s, %s, true from library.local_albums"
            " where album_key = 'rel-harbor'", (GROUP, NOW))
        connection.commit()

    _run(monkeypatch, repository, ids, _undecided, at=NOW + timedelta(days=1))

    assert [(row[0], row[1]) for row in _candidates(setup_url)] == [(1, SECOND)]
