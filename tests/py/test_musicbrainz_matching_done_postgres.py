"""The "matcher is done with this album" reader on real isolated PostgreSQL. Decisions are stored as the
matcher stores them; nothing calls MusicBrainz or Discogs."""
from __future__ import annotations

import pytest

from music_app.services.musicbrainz_matching_done import matching_done
from music_app.services.musicbrainz_release_identity import RELEASE_MATCHER_VERSION
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_release_identity_postgres import GROUP, NOW, _seed

KEYS = ("rel-cedar", "rel-harbor", "rel-else")


def _decide(connection, album_key, *, state="unresolved", diagnostic=None, version=RELEASE_MATCHER_VERSION,
            source="automatic", signals=()):
    connection.execute(
        "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
        " matcher_version, observed_at, signals, diagnostic, decision_source)"
        " select library_id, album_key, %s, %s, %s, %s, %s, %s, %s from library.local_albums where album_key = %s",
        (state, GROUP if state == "release_group" else None, version, NOW, list(signals), diagnostic, source, album_key))


def _done(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        albums = {row["album_key"]: (row["library_id"], row["id"]) for row in connection.execute(
            "select album_key, library_id, id from library.local_albums where album_key = any(%s)", (list(KEYS),))}
        library_id = next(iter(albums.values()))[0]
        found = matching_done(connection, library_id=library_id, album_ids=[album[1] for album in albums.values()])
    return {key for key, (_library, album_id) in albums.items() if album_id in found}


def _group(connection):
    connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                       " values (%s, 'Amber Cedar', %s) on conflict do nothing", (GROUP, NOW))


def test_an_album_without_a_decision_or_decided_by_an_older_matcher_is_not_done(monkeypatch):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _group(connection)
        _decide(connection, "rel-cedar", state="release_group")
        _decide(connection, "rel-harbor", state="release_group", version=1)

    assert _done(setup_url) == {"rel-cedar"}, "a release group by the current matcher is done; rel-else has no row"


@pytest.mark.parametrize("diagnostic,signals,answered,done", [
    ("no_title_match", (), False, False),  # the Discogs lookup has stored no answer yet
    ("no_title_match", (), True, True),
    ("duplicate", (), False, True),  # a copy of another album is never asked on Discogs
    ("budget_exhausted", (), True, False),  # its artist's next job asks it again
    ("budget_exhausted", ("asked_first",), False, False),  # it had its turn: Discogs is asked, not MusicBrainz
    ("budget_exhausted", ("asked_first",), True, True),
])
def test_an_unresolved_album_is_done_once_nothing_more_is_asked_for_it(monkeypatch, diagnostic, signals, answered, done):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _decide(connection, "rel-cedar", diagnostic=diagnostic, signals=signals)
        if answered:
            connection.execute(
                "insert into library.local_album_discogs_lookups (library_id, album_key, state, searched_signature,"
                " observed_at) select library_id, album_key, 'not_found', 'signature', %s from library.local_albums"
                " where album_key = 'rel-cedar'", (NOW,))

    assert _done(setup_url) == ({"rel-cedar"} if done else set())


def test_a_persons_own_choice_is_done_and_an_album_the_matcher_leaves_out_is_not(monkeypatch):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _group(connection)
        _decide(connection, "rel-cedar", state="release_group", version=1, source="manual")
        _decide(connection, "rel-harbor", state="release_group")
        # Every file of rel-harbor is gone from the last scan: the matcher compares none of its tracks.
        connection.execute(
            "insert into library.local_track_files (track_id, private_path, metadata)"
            " select tracks.id, 'C:/Music/' || tracks.track_key || '.flac', '{\"scan_cache\": {\"stale\": true}}'::jsonb"
            " from library.local_tracks tracks join library.local_albums albums on albums.id = tracks.album_id"
            " where albums.album_key = 'rel-harbor'")

    assert _done(setup_url) == {"rel-cedar"}
