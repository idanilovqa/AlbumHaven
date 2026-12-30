"""Album Details' two large statements on the plan their connection makes once and keeps (real isolated PostgreSQL):
each kind of album gives its stored values, exactly as on a plan made for that album alone."""
from __future__ import annotations

import json

import pytest

from music_app.services import library_browse_postgres as browse
from music_app.services import track_rows
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import _dedicated_database_urls_or_skip
from tests.py.test_musicbrainz_release_identity_postgres import NOW, _seed

GROUP = "00000000-0000-4000-8000-0000000000b1"
RELEASE = "00000000-0000-4000-8000-0000000000c1"
SERIES = "00000000-0000-4000-8000-0000000000d1"


@pytest.fixture
def library(monkeypatch):
    """cedar: a release and a series. harbor: a Discogs release alone. else: a correction alone. loose: a release
    decided for an album of loose tracks alone, which is out of scope. none: nothing."""
    setup_url, _repository, _ids, albums = _seed(monkeypatch)
    _setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        run = connection.execute
        run("insert into library.library_roots (library_id, root_path, root_kind, is_active)"
            " select library_id, 'fixture-root', 'main_library', true from library.local_albums limit 1")
        albums["loose"] = run(
            "insert into library.local_albums (library_id, artist_id, album_key, title, metadata) select library_id,"
            " artist_id, 'rel-loose', 'Loose', '{}' from library.local_albums where album_key = 'rel-none'"
            " returning id").fetchone()["id"]
        run("insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
            " track_number, duration_seconds, metadata) select library_id, id, artist_id, 'rel-loose-1', 'Loose Song',"
            " 1, 1, 200, '{}' from library.local_albums where album_key = 'rel-loose'")
        run("insert into library.local_track_files (track_id, library_root_id, private_path, metadata)"
            " select tracks.id, (select max(id) from library.library_roots),"
            " 'fixture-root/' || tracks.track_key || '.flac', jsonb_build_object('scan_cache', jsonb_build_object("
            " 'stale', false, 'file_entry', case tracks.track_key when 'rel-loose-1' then"
            " '{\"local_album_membership_problem\": \"Set apart\"}'::jsonb else '{}' end))"
            " from library.local_tracks tracks")
        run("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
            " values (%s, 'Amber Cedar', %s)", (GROUP, NOW))
        run("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit, media,"
            " refreshed_at) values (%s, %s, 'Amber Cedar', %s, '[]', %s)",
            (RELEASE, GROUP, json.dumps([{"name": "Ivory Lantern", "artist_name": "Amberline"}]), NOW))
        run("insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
            " release_mbid, decision_source, matcher_version, observed_at) select library_id, album_key, 'release', %s,"
            " %s, 'automatic', 14, %s from library.local_albums where album_key in ('rel-cedar', 'rel-loose')",
            (GROUP, RELEASE, NOW))
        run("insert into integration.musicbrainz_series (mbid, name, refreshed_at) values (%s, 'Lantern Tales', %s)",
            (SERIES, NOW))
        run("insert into integration.musicbrainz_release_group_series (release_group_mbid, series_mbid)"
            " values (%s, %s)", (GROUP, SERIES))
        run("insert into integration.discogs_releases (id, title, refreshed_at) values (601, 'Harbor Field', %s)",
            (NOW,))
        run("insert into library.local_album_discogs_releases (library_id, album_key, discogs_release_id, observed_at)"
            " select library_id, album_key, 601, %s from library.local_albums where album_key = 'rel-harbor'", (NOW,))
        run("insert into library.local_album_musicbrainz_correction_rows (library_id, album_key, field, current_value,"
            " proposed_value, kind, mode) select library_id, album_key, 'album', title, 'Willow Gate', 'album_title',"
            " 'auto' from library.local_albums where album_key = 'rel-else'")
    try:
        yield runtime_url, albums
    finally:
        isolatedPostgres.reset_application_tables(setup_url)


class _Both:
    """Runs each statement as the page does, and again planned for its own values alone."""

    def __init__(self, connection):
        self._connection = connection
        self.compared = 0

    def execute(self, statement, params=None, **options):
        cursor = self._connection.execute(statement, params, **options)
        if params is None:
            return cursor
        rows = cursor.fetchall()
        self._connection.execute("set local plan_cache_mode = force_custom_plan")
        assert rows == self._connection.execute(statement, params, prepare=False).fetchall()
        self._connection.execute("set local plan_cache_mode = force_generic_plan")
        self.compared += 1
        return type("Rows", (), {"fetchall": staticmethod(lambda: rows)})


def _shown(detail):
    """The parts of the blocks that tell the kinds of albums apart."""
    release, pages = detail.get("release") or {}, detail.get("pages") or {}
    return {
        "release": release.get("release_mbid"), "credited": [row["name"] for row in release.get("artist_credit") or []],
        "page state": pages.get("state"), "discogs": pages.get("discogs_release_id"),
        "discogs block": (detail.get("discogs") or {}).get("album_key"),
        "series": [row["series_name"] for row in detail.get("series") or []],
        "corrected": [row["proposed_value"] for row in detail.get("shown") or []],
    }


NOTHING = {"release": None, "credited": [], "page state": None, "discogs": None, "discogs block": None, "series": [],
           "corrected": []}
KINDS = {
    "cedar": {**NOTHING, "release": RELEASE, "credited": ["Ivory Lantern"], "page state": "release",
              "series": ["Lantern Tales"]},
    "harbor": {**NOTHING, "discogs": 601, "discogs block": "rel-harbor"},
    "else": {**NOTHING, "corrected": ["Willow Gate"]},
    "loose": NOTHING,
    "none": NOTHING,
}


def test_live_each_kind_of_album_gives_the_same_rows_on_the_kept_plans(library):
    runtime_url, albums = library
    repository = browse.PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"})
    with isolatedPostgres._connect(runtime_url) as connection:
        both = _Both(connection)
        for _pass in range(2):
            for kind, expected in KINDS.items():
                rows = repository._load_album_detail_rows(f"rel-{kind}", connection=both)
                assert {row["album_id"] for row in rows} == {albums[kind]}, kind
                assert _shown(browse._album_musicbrainz_detail(both, albums[kind], credit_keys=["other"])) == expected, kind
        assert both.compared == 4 * len(KINDS)
        connection.commit()
        assert connection.execute("select current_setting('plan_cache_mode') as mode").fetchone()["mode"] == "auto", \
            "the setting outlived the page's transaction"
        plans = connection.execute("select generic_plans, custom_plans from pg_prepared_statements"
                                   " where statement like '%%split_album_groups%%'", prepare=False).fetchall()
    # One plan per statement, never one per album.
    assert sorted(tuple(plan.values()) for plan in plans) == [(2 * len(KINDS), 0)] * 2, plans


def test_live_opening_an_album_works_out_each_songs_credit_line_once(library, monkeypatch):
    runtime_url, _albums = library
    asked = []
    work_out = track_rows._track_row_display_values
    monkeypatch.setattr(track_rows, "_track_row_display_values",
                        lambda track, **options: asked.append(track["title"]) or work_out(track, **options))
    with isolatedPostgres._connect(runtime_url) as connection:
        connection.execute("update library.local_tracks set title = 'Song 2 (feat. Other)'"
                           " where track_key = 'rel-cedar-2'")
        connection.commit()
    details = browse.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url}).build_album_detail_payload("rel-cedar")
    assert [(row["title"], row["secondary_artist"]) for row in details["track_rows"]] == [
        ("Song 1", None), ("Song 2", "feat. Other")]
    assert asked == ["Song 1", "Song 2 (feat. Other)"]
