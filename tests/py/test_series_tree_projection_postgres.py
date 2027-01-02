"""The persisted Series tree projection (migration 0398) on real isolated PostgreSQL.

The tree reads stored
counts per library, kept current album by album through journal marks, after a one-time keyed
backfill with visible progress. Each test owns an isolated database reset to the prepared baseline.
"""
from __future__ import annotations

from datetime import datetime, timezone

from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_series_postgres import (
    CENDREL,
    CORVA,
    METAL_LIST,
    NOW,
    PLAIN,
    _browse,
    _seed_library,
)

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


def series_rule_rows_sql() -> str:
    """The rule a series' gallery follows, computed from every one of its albums: each visible local album of the series ``%(series_mbid)s`` names, unless it is hidden,
    read through the series indexes, whatever its album artist, in the
    series' chronological order: the year of the release group's first release (else the
    matched release's, else the local year), then the series number, then the full date.
    MusicBrainz often gives only a year, so within a year the series number decides."""
    from music_app.services import library_browse_postgres as browse

    return f"""
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        series_albums as materialized (
          select distinct on (integration.musicbrainz_series.mbid, memberships.album_id)
            integration.musicbrainz_series.mbid as series_mbid, memberships.library_id, memberships.album_id,
            memberships.ordering_key
          from integration.musicbrainz_series
          cross join lateral ({browse._series_album_memberships_sql("integration.musicbrainz_series.mbid")}) memberships
          join bootstrap_context on bootstrap_context.library_id = memberships.library_id
          where coalesce(integration.musicbrainz_series.owner_kind, integration.musicbrainz_series.computed_kind) <> 'hidden'
            and integration.musicbrainz_series.mbid = %(series_mbid)s::uuid
          order by integration.musicbrainz_series.mbid, memberships.album_id, memberships.level
        ),
        search_candidate_album_ids as materialized (
          select distinct series_albums.library_id, series_albums.album_id
          from series_albums
          join library.local_albums
            on library.local_albums.id = series_albums.album_id
           and ({browse._visible_album_clause("library.local_albums")})
        ),
        {browse._eligible_album_tracks_cte_sql(candidate_albums_only=True)},
        track_rollups as (
          select eligible_album_tracks.album_id,
                 count(distinct eligible_album_tracks.track_id)::integer as track_count,
                 coalesce(sum(eligible_album_tracks.duration_seconds), 0)::integer as total_duration_seconds
          from eligible_album_tracks
          group by eligible_album_tracks.album_id
        )
        select series.mbid::text as series_mbid, series.name as series_name, series.series_type,
               coalesce(series.owner_kind, series.computed_kind) as series_kind, series.owner_kind as series_owner_kind,
               artists.id as artist_id, artists.name as artist_name, artists.sort_name as artist_sort_name,
               'owner' as featured_kind, albums.id as album_id, albums.album_key, albums.title as album_title,
               albums.release_year as album_release_year, albums.cover_path as album_cover_path,
               albums.metadata as album_metadata, track_rollups.track_count, track_rollups.total_duration_seconds
        from series_albums
        join integration.musicbrainz_series series on series.mbid = series_albums.series_mbid
        join library.local_albums albums on albums.id = series_albums.album_id
        join track_rollups on track_rollups.album_id = albums.id
        left join library.local_artists artists
          on artists.library_id = albums.library_id and artists.id = albums.artist_id
        left join library.local_album_musicbrainz_releases decisions
          on decisions.library_id = albums.library_id and decisions.album_key = albums.album_key
        left join integration.musicbrainz_release_groups release_groups
          on release_groups.mbid = decisions.release_group_mbid
        left join integration.musicbrainz_releases releases on releases.mbid = decisions.release_mbid
        cross join lateral (
          select coalesce(release_groups.first_release_date, releases.release_date, albums.release_year::text) as value
        ) release_date
        order by lower(series.name), series.mbid, left(release_date.value, 4) nulls last,
                 series_albums.ordering_key nulls last, release_date.value, albums.title, albums.album_key
    """


def _live_tree(setup_url, params=ALL):
    """The tree as the Series view counts each series (the projection must equal it)."""
    from music_app.services import library_browse_postgres as browse

    with isolatedPostgres._connect(setup_url) as connection:
        every = [str(row["mbid"]) for row in connection.execute(
            "select mbid from integration.musicbrainz_series order by lower(name), mbid").fetchall()]
        rows = [browse._row_mapping(row) for mbid in every for row in connection.execute(
            series_rule_rows_sql(),
            {**browse._root_sidebar_params(browse._root_sidebar_view_state(params)), "series_mbid": mbid}).fetchall()]
    grouped: dict[str, list] = {}
    for row in rows:
        grouped.setdefault(str(row["series_mbid"]), []).append(row)
    return [{"mbid": mbid, "name": series_rows[0]["series_name"],
             "count": len({row["album_id"] for row in series_rows}),
             "kind": browse._series_projection(series_rows[0])["kind"],
             "owner_kind": series_rows[0]["series_owner_kind"]}
            for mbid, series_rows in grouped.items()]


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
    stored = _tree(setup_url)
    monkeypatch.setattr(_projection(), "BUILDER_VERSION", "test-next")
    # The rows stored so far stay shown, before the new version's backfill and between its batches.
    assert _tree(setup_url) == stored == {"series_sidebar": _live_tree(setup_url)}
    with isolatedPostgres._connect(setup_url) as connection:
        assert _projection().backfill_batch(connection, limit=2, observed_at=NOW) == {
            "checked": 2, "total": 7, "completed": False}
    assert _tree(setup_url) == stored
    assert _backfill(setup_url)[-1] == {"checked": 7, "total": 7, "completed": True}
    assert _tree(setup_url)["series_sidebar"] == _live_tree(setup_url)


def test_with_the_musicbrainz_worker_off_the_tree_fills_in_the_background_pass_a_read_queues(monkeypatch):
    """By default MusicBrainz enrichment is off. The tree's first read queues the
    projections pass, which backfills it; the next read is the tree."""
    from music_app.services import series_tree_projection
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    monkeypatch.setenv(series_tree_projection.ENABLED_KEY, "1")  # conftest keeps it off elsewhere
    setup_url, _albums = _seed_library(monkeypatch)
    # Not _browse, which completes the backfill first: this library's never ran.
    browse = PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": setup_url},
                                             connect=lambda _url: isolatedPostgres._connect(setup_url))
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


_MARK_AGAIN = ("insert into library.series_tree_dirty_albums (library_id, album_id)"
               " select library_id, id from library.local_albums where id = %s"
               " on conflict (library_id, album_id) do update set marked_xid = excluded.marked_xid")


def _marked(connection):
    return [row["album_id"] for row in connection.execute(
        "select album_id from library.series_tree_dirty_albums order by album_id").fetchall()]


def _two_marked_albums(monkeypatch):
    setup_url, albums = _seed_library(monkeypatch)
    _backfill(setup_url)
    first, second = sorted((albums["islet"], albums["rock"]))
    with isolatedPostgres._connect(setup_url) as connection:
        for album_id in (first, second):
            connection.execute(_MARK_AGAIN, (album_id,))
    return setup_url, first, second


def _drainer(setup_url):
    """A connection whose every transaction is the drain's own, and that fails where it would wait for a row."""
    connection = isolatedPostgres._connect(setup_url)
    connection.autocommit = True
    connection.execute("set lock_timeout = '5s'")
    return connection


def test_a_drain_never_waits_for_a_mark_that_an_open_transaction_holds(monkeypatch):
    """A save marks its albums in its own order in one transaction. A drain that had cleared one mark and then
    waited for another, which that save was writing again, stood in the save's way when it marked the first."""
    setup_url, first, second = _two_marked_albums(monkeypatch)
    with isolatedPostgres._connect(setup_url) as saver, _drainer(setup_url) as drainer:
        saver.execute(_MARK_AGAIN, (second,))
        assert _projection().drain(drainer) == 2
        assert _marked(drainer) == [second], "the held mark stays; the other is cleared"
        # The crossing order: the save now marks the album whose mark the drain cleared, and is not held up.
        saver.execute(_MARK_AGAIN, (first,))
        saver.commit()
        assert _marked(drainer) == [first, second]
        assert _projection().drain(drainer) == 2
        assert _marked(drainer) == []


def test_a_batch_whose_marks_are_all_held_ends_the_pass_and_keeps_them(monkeypatch):
    setup_url, first, second = _two_marked_albums(monkeypatch)
    with isolatedPostgres._connect(setup_url) as saver, _drainer(setup_url) as drainer:
        for album_id in (second, first):
            saver.execute(_MARK_AGAIN, (album_id,))
        assert _projection().drain(drainer) == 0
        saver.commit()
        assert _marked(drainer) == [first, second]
