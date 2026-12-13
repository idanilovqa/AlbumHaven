"""The one-time repair of stored original years under the current year rule (0289).

Each test owns a freshly migrated isolated database (schemas dropped and re-applied).
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from music_app.services.musicbrainz_release_identity_postgres import MusicBrainzReleaseIdentityPostgresRepository
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_artist_migration_postgres import leave_setup_database_migrated  # noqa: F401
from tests.py.test_musicbrainz_release_identity_postgres import NOW, _seed

pytestmark = pytest.mark.usefixtures("leave_setup_database_migrated")


def _decide(connection, album_key, number, *, group_title, secondary=(), first="1983", source="automatic",
            original=1983):
    """The album decided on a release group, its original year stored under the old rule, and its
    original-year proposal for Edits Queue."""
    group = f"00000000-0000-4000-8000-0000000e{number:04d}"
    connection.execute(
        "insert into integration.musicbrainz_release_groups (mbid, title, secondary_types, first_release_date,"
        " refreshed_at) values (%s, %s, %s::text[], %s, %s)", (group, group_title, list(secondary), first, NOW))
    connection.execute(
        "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
        " decision_source, matcher_version, observed_at, original_year)"
        " select library_id, album_key, 'release_group', %s, %s, 4, %s, %s from library.local_albums"
        " where album_key = %s", (group, source, NOW, original, album_key))
    connection.execute(
        "insert into library.local_album_musicbrainz_proposals (library_id, album_key, field, disc_number,"
        " track_number, current_value, proposed_value, kind, release_group_mbid, observed_at)"
        " select library_id, album_key, 'year', 0, 0, '1993', %s, 'original_year', %s, %s"
        " from library.local_albums where album_key = %s", (str(original), group, NOW, album_key))


def _seeded(monkeypatch):
    setup_url, repository, _ids, albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        # Titled "Amber Cedar", matched to a compilation (the old rule took its 1983 year).
        _decide(connection, "rel-cedar", 1, group_title="Best Of", secondary=["Compilation"])
        # "Harbor Field" matched to a 2-in-1 group.
        _decide(connection, "rel-harbor", 2, group_title="Harbor Field / Elsewhere", first="2008", original=2008)
        # The owner's own decision on a compilation is never repaired.
        _decide(connection, "rel-else", 3, group_title="Hits", secondary=["Compilation"], source="manual")
        # A plain album group: its year stands.
        _decide(connection, "rel-none", 4, group_title="Nothing", first="1991", original=1991)
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
    return setup_url, repository, albums


class _Interrupted:
    """A connection that fails when the batch would move the repair's cursor."""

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
        if "update library.musicbrainz_original_year_repair" in str(sql):
            raise RuntimeError("interrupted")
        return self._connection.execute(sql, *args, **kwargs)


def _interrupted(setup_url):
    return MusicBrainzReleaseIdentityPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url},
        connect=lambda _url: _Interrupted(isolatedPostgres._connect(setup_url)))


def _years(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        decisions = {row["album_key"]: row["original_year"] for row in connection.execute(
            "select album_key, original_year from library.local_album_musicbrainz_releases")}
        proposals = {row["album_key"] for row in connection.execute(
            "select album_key from library.local_album_musicbrainz_proposals where field = 'year'")}
        marked = {row["album_id"] for row in connection.execute(
            "select album_id from library.musicbrainz_correction_refresh_marks")}
    return decisions, proposals, marked


def test_the_repair_clears_compilation_and_two_in_one_years_in_keyed_batches_and_marks_those_albums(monkeypatch):
    setup_url, repository, albums = _seeded(monkeypatch)

    progress = [repository.repair_original_years(limit=2, observed_at=NOW + timedelta(minutes=step))
                for step in range(3)]

    # Visible progress, one batch at a time, then the completion marker.
    assert [(p["checked"], p["total"], p["completed"]) for p in progress[:2]] == [(2, 3, False), (3, 3, True)]
    assert progress[2] is None
    assert progress[1]["repaired"] == 2
    decisions, proposals, marked = _years(setup_url)
    assert decisions == {"rel-cedar": None, "rel-harbor": None, "rel-else": 1983, "rel-none": 1991}
    assert proposals == {"rel-else", "rel-none"}
    assert marked == {albums["cedar"], albums["harbor"]}


def test_the_repair_runs_once_and_resumes_where_an_interrupted_batch_left_off(monkeypatch):
    setup_url, repository, _albums = _seeded(monkeypatch)
    assert repository.repair_original_years(limit=1, observed_at=NOW)["checked"] == 1
    # A batch interrupted before its cursor moves rolls back whole.
    with pytest.raises(RuntimeError):
        _interrupted(setup_url).repair_original_years(limit=1, observed_at=NOW)
    assert _years(setup_url)[0]["rel-harbor"] == 2008

    finished = [repository.repair_original_years(limit=5, observed_at=NOW) for _ in range(2)]

    assert (finished[0]["checked"], finished[0]["total"], finished[0]["completed"]) == (3, 3, True)
    assert finished[1] is None
    assert _years(setup_url)[0]["rel-harbor"] is None
