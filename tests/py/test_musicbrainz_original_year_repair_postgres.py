"""The one-time repair of stored original years under the current year rule (0289).

Each test owns an isolated database reset to the prepared baseline.
"""
from __future__ import annotations

import json
from datetime import timedelta

import pytest

from music_app.services.musicbrainz_release_identity_postgres import (
    JOB_KIND,
    MusicBrainzReleaseIdentityPostgresRepository,
)
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_release_identity_postgres import NOW, _seed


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
        # Titled "Amber Cedar", matched to a compilation: its own first year stands.
        _decide(connection, "rel-cedar", 1, group_title="Best Of", secondary=["Compilation"])
        # "Harbor Field" matched to a 2-in-1 group.
        _decide(connection, "rel-harbor", 2, group_title="Harbor Field / Elsewhere", first="2008", original=2008)
        # The library owner's own decision is never repaired, not even on a 2-in-1 group.
        _decide(connection, "rel-else", 3, group_title="Elsewhere / Hits", source="manual")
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


def test_the_repair_clears_and_marks_two_in_one_years_in_keyed_batches_and_keeps_a_compilations_year(monkeypatch):
    setup_url, repository, albums = _seeded(monkeypatch)

    progress = [repository.repair_original_years(limit=2, observed_at=NOW + timedelta(minutes=step))
                for step in range(3)]

    # Visible progress, one batch at a time, then the completion marker.
    assert [(p["checked"], p["total"], p["completed"]) for p in progress[:2]] == [(2, 3, False), (3, 3, True)]
    assert progress[2] is None
    assert progress[1]["repaired"] == 1
    decisions, proposals, marked = _years(setup_url)
    assert decisions == {"rel-cedar": 1983, "rel-harbor": None, "rel-else": 1983, "rel-none": 1991}
    assert proposals == {"rel-cedar", "rel-else", "rel-none"}
    assert marked == {albums["harbor"]}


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


def _release(connection, album_key, number, *, title, status="Official", tracks=("Song 1", "Song 2"),
             disc=None, signals=("track_list", "track_count")):
    """The album decided on a stored release with these track titles."""
    group, release = f"00000000-0000-4000-8000-0000000e{number:04d}", f"00000000-0000-4000-8000-0000000f{number:04d}"
    connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                       " values (%s, 'Group', %s)", (group, NOW))
    connection.execute(
        "insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, status, media, refreshed_at)"
        " values (%s, %s, %s, %s, %s::jsonb, %s)",
        (release, group, title, status, json.dumps([{"position": 1, "tracks": [
            {"position": n, "title": t} for n, t in enumerate(tracks, start=1)]}]), NOW))
    connection.execute(
        "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
        " release_mbid, disc_position, signals, decision_source, matcher_version, observed_at)"
        " select library_id, album_key, 'release', %s, %s, %s, %s::text[], 'automatic', 4, %s"
        " from library.local_albums where album_key = %s", (group, release, disc, list(signals), NOW, album_key))


@pytest.mark.parametrize("release, requeued", [
    ({"title": "Vvomr Tok", "status": "Pseudo-Release", "tracks": ("Pesnya", "Vtoraya")}, True),
    ({"title": "Vvomr Tok", "tracks": ("Pesnya", "Vtoraya")}, True),  # a Latin-script release
    ({"title": "Вvомр Ток", "tracks": ("Песня", "Вторая")}, False),  # the original script
], ids=["a Pseudo-Release", "a Latin-script release", "the original script"])
def test_an_album_in_another_script_matched_to_a_latin_release_is_queued_once_for_the_matcher(
        monkeypatch, release, requeued):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_albums set title = 'Вvомр Ток' where album_key = 'rel-cedar'")
        _release(connection, "rel-cedar", 1, **release)
        connection.execute("delete from ops.metadata_enrichment_jobs")

    progress = repository.repair_original_years(limit=10, observed_at=NOW)

    assert progress["requeued"] == int(requeued)
    assert _queued(setup_url) == ([ids["amber"]] if requeued else [])


@pytest.mark.parametrize("signals, requeued", [
    (("track_count",), True), (("track_count", "durations"), False), (("track_list", "track_count"), False),
], ids=["count only", "durations", "track list"])
def test_a_disc_matched_without_track_evidence_is_queued_once_for_the_matcher(monkeypatch, signals, requeued):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _release(connection, "rel-harbor", 2, title="Sunset", disc=2, signals=signals)
        connection.execute("delete from ops.metadata_enrichment_jobs")

    first = repository.repair_original_years(limit=10, observed_at=NOW)
    assert repository.repair_original_years(limit=10, observed_at=NOW) is None

    assert first["requeued"] == int(requeued)
    assert _queued(setup_url) == ([ids["amber"]] if requeued else [])


@pytest.mark.parametrize("beside", [False, True], ids=["alone", "beside an album with an artist"])
def test_an_album_without_a_local_artist_is_queued_itself_and_the_repair_ends(monkeypatch, beside):
    setup_url, repository, ids, albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_albums set artist_id = null where album_key = 'rel-harbor'")
        _release(connection, "rel-harbor", 2, title="Sunset", disc=2, signals=("track_count",))
        if beside:
            _release(connection, "rel-cedar", 1, title="Amber Cedar", disc=2, signals=("track_count",))
        connection.execute("delete from ops.metadata_enrichment_jobs")

    progress = repository.repair_original_years(limit=10, observed_at=NOW)

    assert (progress["requeued"], progress["completed"]) == (1 + beside, True)
    assert repository.repair_original_years(limit=10, observed_at=NOW) is None
    with isolatedPostgres._connect(setup_url) as connection:
        queued = {(row["local_artist_id"], row["local_album_id"]) for row in connection.execute(
            "select local_artist_id, local_album_id from ops.metadata_enrichment_jobs where job_kind = %s"
            " and state = 'queued'", (JOB_KIND,))}
    assert queued == {(None, albums["harbor"]), *([(ids["amber"], None)] if beside else [])}


def _queued(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        return [row["local_artist_id"] for row in connection.execute(
            "select local_artist_id from ops.metadata_enrichment_jobs where job_kind = %s and state = 'queued'"
            " order by local_artist_id", (JOB_KIND,))]


def test_an_album_the_owner_kept_against_musicbrainz_is_never_repaired_or_queued(monkeypatch):
    setup_url, repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        # A 2-in-1 group's year the repair would clear, and a disc without track evidence, both kept.
        _decide(connection, "rel-cedar", 1, group_title="Amber Cedar / Best Of")
        _release(connection, "rel-harbor", 2, title="Sunset", disc=2, signals=("track_count",))
        for album_key in ("rel-cedar", "rel-harbor"):
            connection.execute(
                "insert into library.local_album_tag_exceptions (library_id, album_key, field, user_value,"
                " musicbrainz_value, origin, created_at) select library_id, album_key, 'year', '1993', '1983',"
                " 'confirmed_edit', %s from library.local_albums where album_key = %s", (NOW, album_key))
        connection.execute("delete from ops.metadata_enrichment_jobs")

    progress = repository.repair_original_years(limit=10, observed_at=NOW)

    assert (progress["checked"], progress["repaired"], progress["requeued"]) == (2, 0, 0)
    assert _years(setup_url)[0]["rel-cedar"] == 1983
    assert _queued(setup_url) == []


def test_an_album_with_untagged_tracks_beside_a_tagged_disc_is_queued_once(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _release(connection, "rel-cedar", 1, title="Amber Cedar")
        _release(connection, "rel-harbor", 2, title="Harbor Field")
        connection.execute("update library.local_tracks set disc_number = null where track_key = 'rel-cedar-2'")
        connection.execute("delete from ops.metadata_enrichment_jobs")

    progress = repository.repair_original_years(limit=10, observed_at=NOW)

    assert progress["requeued"] == 1
    assert _queued(setup_url) == [ids["amber"]]
