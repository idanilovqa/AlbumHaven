"""The one-time track-order backfill (0396): decisions stored before the matcher proposed track
orders get their proposals, in keyed batches with visible progress, once.

Each test owns a freshly migrated isolated database (schemas dropped and re-applied).
"""
from __future__ import annotations

import json

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_artist_migration_postgres import leave_setup_database_migrated  # noqa: F401
from tests.py.test_musicbrainz_release_identity_postgres import GROUP, NOW, RELEASE, _seed

pytestmark = pytest.mark.usefixtures("leave_setup_database_migrated")

SWAPPED = [{"disc_number": 1, "track_number": 1, "release_disc": 1, "release_position": 2},
           {"disc_number": 1, "track_number": 2, "release_disc": 1, "release_position": 1}]


def _decide(connection, album_key, quality, pairing=(), *, state="release"):
    connection.execute(
        "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
        " release_mbid, decision_source, matcher_version, observed_at, match_quality, track_pairing,"
        " track_order_differs)"
        " select library_id, album_key, %s, %s, %s, 'automatic', 4, %s, %s, %s::jsonb, %s from library.local_albums"
        " where album_key = %s",
        (state, GROUP, RELEASE if state == "release" else None, NOW, quality, json.dumps(list(pairing)),
         quality in {"reordered", "ambiguous"}, album_key))


def _seeded(monkeypatch):
    setup_url, repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, 'Amber Cedar', %s)", (GROUP, NOW))
        connection.execute("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, refreshed_at)"
                           " values (%s, %s, 'Amber Cedar', %s)", (RELEASE, GROUP, NOW))
        _decide(connection, "rel-cedar", "reordered", SWAPPED)
        _decide(connection, "rel-harbor", "reordered", SWAPPED)
        _decide(connection, "rel-else", "order_exact")
        _decide(connection, "rel-none", None, state="release_group")
    return setup_url, repository


def _proposed(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        return sorted((row["album_key"], row["track_number"], row["proposed_value"]) for row in connection.execute(
            "select album_key, track_number, proposed_value from library.local_album_musicbrainz_proposals"
            " where kind = 'track_order'"))


def test_the_backfill_proposes_every_reordered_decisions_order_in_keyed_batches_then_never_again(monkeypatch):
    setup_url, repository = _seeded(monkeypatch)

    # Keyed by album: rel-cedar and rel-else, then rel-harbor and rel-none; the counts add up.
    first = repository.backfill_track_order_proposals(limit=2, observed_at=NOW)
    assert first == {"checked": 2, "total": 4, "proposed": 1, "completed": False}
    assert _proposed(setup_url) == [("rel-cedar", 1, "2"), ("rel-cedar", 2, "1")]

    second = repository.backfill_track_order_proposals(limit=2, observed_at=NOW)
    assert second == {"checked": 4, "total": 4, "proposed": 2, "completed": False}
    assert _proposed(setup_url) == [("rel-cedar", 1, "2"), ("rel-cedar", 2, "1"),
                                    ("rel-harbor", 1, "2"), ("rel-harbor", 2, "1")]
    assert repository.backfill_track_order_proposals(limit=2, observed_at=NOW)["completed"] is True

    assert repository.backfill_track_order_proposals(limit=2, observed_at=NOW) is None, "the marker ends it for good"
    with isolatedPostgres._connect(setup_url) as connection:
        marked = {row["album_key"] for row in connection.execute(
            "select albums.album_key from library.musicbrainz_correction_refresh_marks marks"
            " join library.local_albums albums on albums.id = marks.album_id")}
    assert {"rel-cedar", "rel-harbor"} <= marked, "each new proposal marks its album for the corrections refresh"


class _Interrupted:
    """A connection that fails when the batch would move the backfill's cursor."""

    def __init__(self, connection):
        self._connection = connection

    def __enter__(self):
        self._connection.__enter__()
        return self

    def __exit__(self, *exc):
        return self._connection.__exit__(*exc)

    def __getattr__(self, name):
        return getattr(self._connection, name)

    def execute(self, sql, *args, **kwargs):
        if "update library.musicbrainz_track_order_backfill" in str(sql):
            raise RuntimeError("interrupted")
        return self._connection.execute(sql, *args, **kwargs)


def test_an_interrupted_batch_keeps_neither_its_proposals_nor_its_cursor_and_the_next_run_resumes(monkeypatch):
    from music_app.services.musicbrainz_release_identity_postgres import MusicBrainzReleaseIdentityPostgresRepository

    setup_url, repository = _seeded(monkeypatch)
    interrupted = MusicBrainzReleaseIdentityPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url},
        connect=lambda _url: _Interrupted(isolatedPostgres._connect(setup_url)))

    with pytest.raises(RuntimeError):
        interrupted.backfill_track_order_proposals(limit=2, observed_at=NOW)
    assert _proposed(setup_url) == [], "the batch's proposals roll back with its cursor"

    finished = [repository.backfill_track_order_proposals(limit=5, observed_at=NOW) for _ in range(2)]

    assert finished[0] == {"checked": 4, "total": 4, "proposed": 2, "completed": True}
    assert finished[1] is None, "a completed backfill never runs again"
    assert [key for key, *_ in _proposed(setup_url)] == ["rel-cedar", "rel-cedar", "rel-harbor", "rel-harbor"]
