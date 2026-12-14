"""The persisted Series tree projection (migration 0398) on real isolated PostgreSQL.

Owner 2026-12-14 ("Series kinda opens slightly slower than it should"): the tree reads stored
counts per library, kept current album by album through journal marks, after a one-time keyed
backfill with visible progress. Each test owns a freshly migrated isolated database.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_artist_migration_postgres import leave_setup_database_migrated  # noqa: F401
from tests.py.test_musicbrainz_series_postgres import (
    CENDREL,
    CORVA,
    METAL_LIST,
    NOW,
    PLAIN,
    _browse,
    _seed_library,
)

pytestmark = pytest.mark.usefixtures("leave_setup_database_migrated")

ALL = {"category": ["main_library", "hoard", "new_arrivals"]}


def _projection():
    from music_app.services import series_tree_projection

    return series_tree_projection


def _backfill(setup_url, *, limit=500):
    progress = []
    with isolatedPostgres._connect(setup_url) as connection:
        while (step := _projection().backfill_batch(connection, limit=limit, observed_at=NOW)) is not None:
            progress.append(step)
            if step["completed"]:
                break
    return progress


def _tree(setup_url, params=ALL, statements=None):
    with isolatedPostgres._connect(setup_url) as connection:
        if statements is not None:
            execute = connection.execute

            def recording(sql, *args, **kwargs):
                statements.append(str(sql))
                return execute(sql, *args, **kwargs)

            connection.execute = recording
        return _projection().read_tree(connection, params)


def _counts(setup_url, params=ALL):
    return {item["mbid"]: item["count"] for item in _tree(setup_url, params)["series_sidebar"]}


def _live_tree(setup_url, params=ALL):
    """The tree as the whole-series query counts it (the projection must equal it)."""
    from music_app.services import library_browse_postgres as browse

    with isolatedPostgres._connect(setup_url) as connection:
        rows = [browse._row_mapping(row) for row in connection.execute(
            browse._series_album_rows_sql(),
            {**browse._root_sidebar_params(browse._root_sidebar_view_state(params)), "series_mbid": None}).fetchall()]
    return [{"mbid": mbid, "name": series_rows[0]["series_name"],
             "count": len({row["album_id"] for row in series_rows}),
             "kind": browse._series_projection(series_rows[0])["kind"],
             "owner_kind": series_rows[0]["series_owner_kind"]}
            for mbid, series_rows in browse._group_series_rows(rows).items()]


def test_the_tree_waits_for_its_backfill_and_shows_its_progress(monkeypatch):
    setup_url, _albums = _seed_library(monkeypatch)
    assert _tree(setup_url) == {"series_sidebar": None, "indexing": {"done": 0, "total": 0}}
    progress = _backfill(setup_url, limit=2)
    # Six decided albums with a release group or release, two per batch; then the completion marker.
    assert [(step["checked"], step["total"]) for step in progress] == [(2, 7), (4, 7), (6, 7), (7, 7)]
    assert progress[-1]["completed"] is True
    with isolatedPostgres._connect(setup_url) as connection:
        assert _projection().backfill_batch(connection, limit=2, observed_at=NOW) is None
    assert _tree(setup_url)["series_sidebar"] == _live_tree(setup_url) == [
        {"mbid": CENDREL, "name": "Cendrel Projects", "count": 4, "kind": "series", "owner_kind": None},
        {"mbid": CORVA, "name": "CORVA! TWIN", "count": 1, "kind": "series", "owner_kind": None},
        {"mbid": METAL_LIST, "name": "Example Press: The 100 Greatest Albums of All Time", "count": 2,
         "kind": "featured_in", "owner_kind": None}]


def test_a_read_touches_only_stored_counts_never_albums_tracks_or_series_links(monkeypatch):
    setup_url, _albums = _seed_library(monkeypatch)
    _backfill(setup_url)
    statements = []
    _tree(setup_url, statements=statements)
    text = " ".join(statements).casefold()
    assert "series_tree_counts" in text
    for whole_library_input in ("local_tracks", "local_track_files", "musicbrainz_release_group_series",
                                "musicbrainz_release_series", "local_album_musicbrainz_releases"):
        assert whole_library_input not in text, whole_library_input
    assert len(statements) <= 3


def test_a_new_decision_and_a_new_series_link_are_counted_by_the_next_read(monkeypatch):
    setup_url, albums = _seed_library(monkeypatch)
    _backfill(setup_url)
    with isolatedPostgres._connect(setup_url) as connection:
        # A lookup links the Elsewhere release group to Cendrel Projects.
        connection.execute("insert into integration.musicbrainz_release_group_series (release_group_mbid,"
                           " series_mbid) values (%s, %s)", (PLAIN, CENDREL))
    assert _counts(setup_url)[CENDREL] == 5
    with isolatedPostgres._connect(setup_url) as connection:
        # The album is unlinked: its decision goes, and so does its place in the series.
        connection.execute("delete from library.local_album_musicbrainz_releases where album_key = 'plain'")
    assert _counts(setup_url)[CENDREL] == 4
    assert _tree(setup_url)["series_sidebar"] == _live_tree(setup_url)


def test_an_album_whose_tracks_leave_the_albums_or_that_is_deleted_leaves_the_tree(monkeypatch):
    setup_url, albums = _seed_library(monkeypatch)
    _backfill(setup_url)
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums where id = %s",
                                        (albums["kestova"],)).fetchone()["library_id"]
        # Kestova's only track becomes an interview: no eligible track is left. Written as Rules writes
        # one, with the track's id (the journal marks its album by it).
        connection.execute("insert into library.exception_overrides (library_id, track_id, track_key, override_payload)"
                           " select %s, id, %s, jsonb_build_object('exception_type', 'interview')"
                           " from library.local_tracks where album_id = %s",
                           (library_id, "C:\\Fixture\\kestova\\01.flac", albums["kestova"]))
    assert _counts(setup_url) == {CENDREL: 3, CORVA: 1, METAL_LIST: 1}
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.local_tracks where album_id = %s", (albums["islet"],))
        connection.execute("delete from library.local_albums where id = %s", (albums["islet"],))
    assert _counts(setup_url) == {CENDREL: 2, CORVA: 1}
    assert _tree(setup_url)["series_sidebar"] == _live_tree(setup_url)


def test_categories_filter_the_stored_counts_like_the_gallery(monkeypatch):
    setup_url, albums = _seed_library(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_albums set metadata = metadata || jsonb_build_object("
                           "'root_provenance', jsonb_build_object('primary_category', 'hoard', 'categories',"
                           " jsonb_build_array('hoard'))) where id = any(%s)", ([albums["islet"], albums["rock"]],))
    _backfill(setup_url)
    for params in ({"category": ["main_library"]}, {"category": ["hoard"]}, {}, ALL):
        assert _tree(setup_url, params)["series_sidebar"] == _live_tree(setup_url, params), params
    assert _counts(setup_url, {"category": ["main_library"]}) == {CENDREL: 3, METAL_LIST: 1}
    assert _counts(setup_url, {"category": ["hoard"]}) == {CENDREL: 1, CORVA: 1, METAL_LIST: 1}


def test_a_hidden_or_reclassified_series_needs_no_mark(monkeypatch):
    setup_url, _albums = _seed_library(monkeypatch)
    _backfill(setup_url)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update integration.musicbrainz_series set owner_kind = 'hidden' where mbid = %s", (CORVA,))
        connection.execute("update integration.musicbrainz_series set owner_kind = 'series' where mbid = %s",
                           (METAL_LIST,))
        assert connection.execute("select count(*) as marks from library.series_tree_dirty_albums").fetchone()[
            "marks"] == 0
    tree = _tree(setup_url)["series_sidebar"]
    assert CORVA not in {item["mbid"] for item in tree}
    assert {item["mbid"]: (item["kind"], item["owner_kind"]) for item in tree}[METAL_LIST] == ("series", "series")
    assert tree == _live_tree(setup_url)


def test_a_read_evaluates_a_few_marked_albums_and_leaves_a_large_backlog_to_the_worker(monkeypatch):
    setup_url, albums = _seed_library(monkeypatch)
    _backfill(setup_url)
    projection = _projection()
    monkeypatch.setattr(projection, "INLINE_ALBUM_LIMIT", 1)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("insert into integration.musicbrainz_release_group_series (release_group_mbid,"
                           " series_mbid) values (%s, %s)", (PLAIN, CORVA))
        connection.execute("update library.local_albums set title = title || ' ' where id = %s", (albums["rock"],))
        assert connection.execute("select count(*) as marks from library.series_tree_dirty_albums").fetchone()[
            "marks"] == 2
    # Two marks are more than the read evaluates: it serves the stored counts.
    assert _counts(setup_url)[CORVA] == 1
    with isolatedPostgres._connect(setup_url) as connection:
        assert projection.drain(connection, limit=500) == 2
        assert connection.execute("select count(*) as marks from library.series_tree_dirty_albums").fetchone()[
            "marks"] == 0
    assert _counts(setup_url)[CORVA] == 2
    assert _tree(setup_url)["series_sidebar"] == _live_tree(setup_url)


def test_a_new_builder_version_backfills_again(monkeypatch):
    setup_url, _albums = _seed_library(monkeypatch)
    _backfill(setup_url)
    monkeypatch.setattr(_projection(), "BUILDER_VERSION", "test-next")
    assert _tree(setup_url)["series_sidebar"] is None
    assert _backfill(setup_url)[-1] == {"checked": 7, "total": 7, "completed": True}
    assert _tree(setup_url)["series_sidebar"] == _live_tree(setup_url)


def test_with_the_musicbrainz_worker_off_the_tree_fills_in_the_background_pass_a_read_queues(monkeypatch):
    """Owner default and Sandbox2: MusicBrainz enrichment is off. The tree's first read queues the
    projections pass, which backfills it; the next read is the tree."""
    from music_app.services import series_tree_projection

    monkeypatch.setenv(series_tree_projection.ENABLED_KEY, "1")  # conftest keeps it off elsewhere
    setup_url, _albums = _seed_library(monkeypatch)
    browse = _browse(setup_url)
    assert not browse._config.get("MUSICBRAINZ_ENRICHMENT_ENABLED")
    assert not browse._config.get("MUSICBRAINZ_ENRICHMENT_WORKER_ENABLED")
    assert browse.build_series_tree(query_params=ALL) == {"series_sidebar": None, "indexing": {"done": 0, "total": 0}}
    series_tree_projection.wait_for_background_work()
    assert browse.build_series_tree(query_params=ALL)["series_sidebar"] == _live_tree(setup_url)
    # A large backlog of marks goes to the same pass, which leaves none.
    monkeypatch.setattr(series_tree_projection, "INLINE_ALBUM_LIMIT", 0)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("insert into integration.musicbrainz_release_group_series (release_group_mbid,"
                           " series_mbid) values (%s, %s)", (PLAIN, CORVA))
    assert _counts(setup_url)[CORVA] == 1
    browse.build_series_tree(query_params=ALL)
    series_tree_projection.wait_for_background_work()
    with isolatedPostgres._connect(setup_url) as connection:
        assert connection.execute("select count(*) as marks from library.series_tree_dirty_albums").fetchone()[
            "marks"] == 0
    assert _counts(setup_url)[CORVA] == 2
