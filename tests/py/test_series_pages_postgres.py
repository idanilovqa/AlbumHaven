"""A series' gallery by pages (migration 0943) on real isolated PostgreSQL: the whole count with the first page, the
series' own order across page borders. What a page reads is measured by
test_library_route_scanned_rows_postgres.py::test_live_a_series_opens_by_the_page_at_any_size.

The order is checked against the rule computed from every album of the series (``series_rule_rows_sql``). Each test
owns an isolated database reset to the prepared baseline.
"""
from __future__ import annotations

import pytest

from music_app.services import series_tree_projection
from music_app.services.library_browse_postgres import (
    GalleryProjectionPending, PostgresLibraryBrowseRepository, _root_sidebar_view_state,
)
from music_app.services.gallery_projection_postgres import gallery_projection_scope_key
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_series_postgres import (
    CENDREL, INFERNO, KESTOVA, NOW, _browse as _backfilled_browse, _database, _seed_library,
)
from tests.py.test_series_tree_projection_postgres import series_rule_rows_sql

LONG = "00000000-0000-4000-8000-00000000a001"
SMALL = 260


def _add_series(setup_url, library_id, first, last):
    """Albums ``first``..``last`` of one series, each with a song and a release group of its own. Many share a year,
    some have no date and some no number; titles and keys run against the numbers, and
    the edition tells albums of one title and year apart. As many albums again are in no series."""
    with isolatedPostgres._connect(setup_url) as connection:
        params = {"first": first, "last": last, "library": library_id, "series": LONG, "now": NOW}
        connection.execute("insert into integration.musicbrainz_series (mbid, name, series_type, refreshed_at)"
                           " values (%(series)s, 'Long Meadow', 'Release group series', %(now)s)"
                           " on conflict do nothing", params)
        connection.execute("insert into library.local_artists (library_id, artist_key, name, sort_name, metadata)"
                           " values (%(library)s, 'meadow', 'Meadow', 'Meadow', '{}'::jsonb) on conflict do nothing",
                           params)
        for kind in ("member", "other"):
            connection.execute(
                "insert into library.local_albums (library_id, artist_id, album_key, title, release_year, metadata)"
                " select artists.library_id, artists.id, %(kind)s || '::' || md5(n::text),"
                "        'Field ' || (9 - n %% 10), case when n %% 11 > 0 then 1990 end,"
                "        jsonb_build_object('edition', %(kind)s || ' ' || n)"
                " from generate_series(%(first)s::int, %(last)s::int) n cross join library.local_artists artists"
                " where artists.library_id = %(library)s and artists.artist_key = 'meadow'", {**params, "kind": kind})
        connection.execute(
            "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
            " track_number, duration_seconds, metadata)"
            " select albums.library_id, albums.id, albums.artist_id, albums.album_key, 'Song', 1, 1, 200, '{}'::jsonb"
            " from library.local_albums albums join library.local_artists artists on artists.id = albums.artist_id"
            " where artists.artist_key = 'meadow' and not exists ("
            "   select 1 from library.local_tracks tracks where tracks.album_id = albums.id)", params)
        connection.execute(
            "insert into library.local_track_files (track_id, private_path)"
            " select tracks.id, 'C:\\Fixture\\' || md5(tracks.track_key) || '\\01.flac'"
            " from library.local_tracks tracks where tracks.title = 'Song' and not exists ("
            "   select 1 from library.local_track_files files where files.track_id = tracks.id)", params)
        connection.execute(
            "insert into integration.musicbrainz_release_groups (mbid, title, first_release_date, refreshed_at)"
            " select md5('meadow' || n)::uuid, 'Field', case when n %% 7 > 0 then (1980 + n %% 6)::text"
            "          || case when n %% 5 = 0 then '-0' || (1 + n %% 9) else '' end end, %(now)s"
            " from generate_series(%(first)s::int, %(last)s::int) n", params)
        connection.execute(
            "insert into integration.musicbrainz_release_group_series (release_group_mbid, series_mbid, ordering_key)"
            " select md5('meadow' || n)::uuid, %(series)s, case when n %% 13 > 0 then 5000 - n / 3 end"
            " from generate_series(%(first)s::int, %(last)s::int) n", params)
        connection.execute(
            "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
            " decision_source, matcher_version, observed_at)"
            " select %(library)s, 'member::' || md5(n::text), 'release_group', md5('meadow' || n)::uuid, 'automatic',"
            "        2, %(now)s from generate_series(%(first)s::int, %(last)s::int) n", params)


def _browse(setup_url):
    """The library's reads once the projection is settled: backfilled, and no album marked by the seeding waits."""
    browse = _backfilled_browse(setup_url)
    with isolatedPostgres._connect(setup_url) as connection:
        while series_tree_projection.drain(connection):
            pass
    return browse


def _rule_order(setup_url, series, categories=()):
    with isolatedPostgres._connect(setup_url) as connection:
        return [row["album_key"] for row in connection.execute(series_rule_rows_sql(), {
            "series_mbid": series, "category_count": len(categories),
            "visible_categories": list(categories)}).fetchall()]


def _keys(payload):
    return [album["key"] for group in payload["artist_groups"] for album in group["albums"]]


def _pages(browse, series, **params):
    pages, cursor = [], None
    while cursor or not pages:
        pages.append(browse.build_series_payload(query_params={
            "series": series, **params, **({"gallery_cursor": cursor} if cursor else {})}))
        cursor = pages[-1]["gallery_page"]["next_cursor"]
        assert pages[-1]["gallery_page"]["has_more"] is (cursor is not None)
    return pages


def test_the_first_page_has_the_whole_count_and_the_pages_together_the_series_order(monkeypatch):
    setup_url, library_id = _database(monkeypatch)
    _add_series(setup_url, library_id, 1, SMALL)
    pages = _pages(_browse(setup_url), LONG)

    assert [len(_keys(page)) for page in pages] == [200, 60]
    assert [(page["album_count"], page["series"]["album_count"]) for page in pages] == [(SMALL, SMALL)] * 2
    shown = [key for page in pages for key in _keys(page)]
    assert shown == _rule_order(setup_url, LONG), "the order of the series, across the page borders"
    assert len(set(shown)) == SMALL
    # Every page continues the one group of the series.
    assert {group["artist"] for page in pages for group in page["artist_groups"]} == {"Long Meadow"}
    # A page border inside albums of one year, one number or one title gives the same order at any page size.
    monkeypatch.setattr(series_tree_projection, "PAGE_SIZE", 7)
    assert [key for page in _pages(_browse(setup_url), LONG) for key in _keys(page)] == shown


def test_only_the_shown_sources_are_counted_and_paged(monkeypatch):
    setup_url, library_id = _database(monkeypatch)
    _add_series(setup_url, library_id, 1, SMALL)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_albums set metadata = metadata || jsonb_build_object("
                           "'root_provenance', jsonb_build_object('primary_category', 'hoard')) where id % 2 = 0")
    pages = _pages(_browse(setup_url), LONG, category=["hoard"], gallery_scope="all")
    expected = _rule_order(setup_url, LONG, ("hoard",))
    assert 0 < len(expected) < SMALL
    assert [key for page in pages for key in _keys(page)] == expected
    assert pages[0]["album_count"] == len(expected)


def test_a_change_of_the_series_restarts_a_later_page_and_a_change_elsewhere_does_not(monkeypatch):
    setup_url, library_id = _database(monkeypatch)
    _add_series(setup_url, library_id, 1, SMALL)
    browse = _browse(setup_url)
    before = _rule_order(setup_url, LONG)
    first = browse.build_series_payload(query_params={"series": LONG})
    later = {"series": LONG, "gallery_cursor": first["gallery_page"]["next_cursor"]}

    def run(statement, *params):
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute(statement, params)

    run("update library.local_albums set title = 'Elsewhere' where album_key = 'other::' || md5('1')")
    run("update library.local_albums set release_year = release_year where album_key = %s", before[0])
    second = browse.build_series_payload(query_params=later)
    assert (_keys(second), second["gallery_page"]["revision"]) == (before[200:], first["gallery_page"]["revision"])

    group = "(select release_group_mbid from library.local_album_musicbrainz_releases where album_key = %s)"
    revisions = [first["gallery_page"]["revision"]]
    for statement, key in (
            # A corrected date, a changed number, another title, and an album whose songs leave it.
            (f"update integration.musicbrainz_release_groups set first_release_date = '1901' where mbid = {group}", before[230]),
            ("update integration.musicbrainz_release_group_series set ordering_key = 1"
             f" where release_group_mbid = {group}", before[90]),
            ("update library.local_albums set title = 'A Title Before Every Field' where album_key = %s", before[40]),
            ("delete from library.local_tracks where album_id = (select id from library.local_albums"
             " where album_key = %s)", before[60])):
        run(statement, key)
        with pytest.raises(series_tree_projection.SeriesPagesChanged):
            browse.build_series_payload(query_params=later)
        pages = _pages(browse, LONG)
        assert [shown for page in pages for shown in _keys(page)] == _rule_order(setup_url, LONG)
        revisions.append(pages[0]["gallery_page"]["revision"])
        later["gallery_cursor"] = pages[0]["gallery_page"]["next_cursor"]
    assert len(set(revisions)) == 5
    assert pages[0]["album_count"] == SMALL - 1


def test_a_view_read_again_holds_what_it_showed(monkeypatch):
    setup_url, library_id = _database(monkeypatch)
    _add_series(setup_url, library_id, 1, SMALL)
    browse = _browse(setup_url)
    order = _rule_order(setup_url, LONG)
    pages = _pages(browse, LONG)
    whole = browse.build_series_payload(query_params={
        "series": LONG, "gallery_through": pages[1]["gallery_page"]["end_cursor"]})
    assert (_keys(whole), whole["gallery_page"]["has_more"], whole["gallery_page"]["next_cursor"]) == (order, False, None)

    # The way back to an album: every album up to it; near the start still a whole page.
    ids = {album["key"]: album["album_id"] for page in pages for album in page["artist_groups"][0]["albums"]}
    back = browse.build_series_payload(query_params={"series": LONG, "gallery_through_album": str(ids[order[229]])})
    assert _keys(back) == order[:230]
    assert _keys(browse.build_series_payload(query_params={
        "series": LONG, "gallery_cursor": back["gallery_page"]["next_cursor"]})) == order[230:]
    near = browse.build_series_payload(query_params={"series": LONG, "gallery_through_album": str(ids[order[3]])})
    assert _keys(near) == order[:200]
    # An album that is not in the series: its first page.
    assert _keys(browse.build_series_payload(query_params={
        "series": LONG, "gallery_through_album": "999999999"})) == order[:200]
    # The place on screen holds though the series changed meanwhile: its album left, its neighbours stay.
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.local_tracks where album_id = %s", (ids[order[229]],))
    again = browse.build_series_payload(query_params={
        "series": LONG, "gallery_through": back["gallery_page"]["end_cursor"]})
    assert _keys(again) == order[:229]


def test_a_corrected_date_number_or_title_moves_the_album(monkeypatch):
    setup_url, albums = _seed_library(monkeypatch)
    browse = _browse(setup_url)

    def names():
        return [album["name"] for album in browse.build_series_payload(
            query_params={"series": CENDREL})["artist_groups"][0]["albums"]]

    assert names() == ["Kestova", "Garnet! One Suite for the Gardener", "Dorin's Island", "Islet, A Grand Piano Excursion"]
    changes = (
        ("update integration.musicbrainz_release_groups set first_release_date = '2020' where mbid = %s", (KESTOVA,)),
        ("update integration.musicbrainz_release_group_series set ordering_key = 1 where release_group_mbid = %s",
         (INFERNO,)),
        ("update library.local_albums set title = 'Aster' where id = %s", (albums["islet"],)))
    seen = []
    for statement, params in changes:
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute(statement, params)
        seen.append(names())
    assert seen == [
        ["Garnet! One Suite for the Gardener", "Dorin's Island", "Islet, A Grand Piano Excursion", "Kestova"],
        ["Dorin's Island", "Garnet! One Suite for the Gardener", "Islet, A Grand Piano Excursion", "Kestova"],
        ["Dorin's Island", "Garnet! One Suite for the Gardener", "Aster", "Kestova"]]


def test_an_album_whose_songs_joined_another_album_has_no_card_of_its_own(monkeypatch):
    """A joined bonus disc's songs are the main album's, so the series shows one card for both."""
    setup_url, albums = _seed_library(monkeypatch)
    browse = _browse(setup_url)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_tracks set album_id = %s, disc_number = 2 where album_id = %s",
                           (albums["inferno"], albums["giallo"]))
    payload = browse.build_series_payload(query_params={"series": CENDREL})
    assert payload["album_count"] == 3
    [group] = payload["artist_groups"]
    assert [(album["name"], album["track_count_preview"]) for album in group["albums"]] == [
        ("Kestova", 1), ("Dorin's Island", 2), ("Islet, A Grand Piano Excursion", 1)]


def test_a_series_waits_for_the_one_time_backfill_instead_of_showing_a_part(monkeypatch):
    setup_url, _albums = _seed_library(monkeypatch)
    browse = PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": setup_url},
                                             connect=lambda _url: isolatedPostgres._connect(setup_url))
    with pytest.raises(GalleryProjectionPending):
        browse.build_series_payload(query_params={"series": CENDREL})


def test_an_update_shows_every_album_while_the_places_are_filled_in_batches(monkeypatch):
    """A library whose tree an earlier version finished: its rows have no places yet."""
    setup_url, library_id = _database(monkeypatch)
    _add_series(setup_url, library_id, 1, SMALL)
    browse = _browse(setup_url)
    order = _rule_order(setup_url, LONG)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.series_tree_backfill set builder_version = '1'")
        connection.execute("update library.series_tree_albums set place_year = default, place_number = default,"
                           " place_date = default, place_title = default, place_key = default")
    steps = 0
    while True:
        pages = _pages(browse, LONG)
        assert sorted(key for page in pages for key in _keys(page)) == sorted(order)
        assert pages[0]["album_count"] == SMALL
        assert {item["mbid"]: item["count"] for item in browse.build_series_tree()["series_sidebar"]} == {LONG: SMALL}
        with isolatedPostgres._connect(setup_url) as connection:
            step = series_tree_projection.backfill_batch(connection, limit=100, observed_at=NOW)
        if step is None:
            break
        steps += 1
        assert (step["total"], step["checked"]) == (SMALL, min(SMALL, 100 * steps))
    assert steps == 3
    assert [key for page in _pages(browse, LONG) for key in _keys(page)] == order


def test_a_page_shows_the_stored_cards_and_builds_only_an_album_without_one(monkeypatch):
    from music_app.services import library_browse_postgres as browse_module

    setup_url, albums = _seed_library(monkeypatch)
    browse = _browse(setup_url)
    built = browse.build_series_payload(query_params={"series": CENDREL})
    scope = gallery_projection_scope_key(_root_sidebar_view_state({}))
    _store_cards(setup_url, scope, "albums.id <> %s", albums["giallo"])
    asked = []
    rule = browse_module._series_page_rows_sql
    monkeypatch.setattr(browse_module, "_series_page_rows_sql", lambda: asked.append(1) or rule())
    assert browse.build_series_payload(query_params={"series": CENDREL}) == built, "a card says what its songs say"
    assert len(asked) == 1
    _store_cards(setup_url, scope, "albums.id = %s", albums["giallo"])
    assert browse.build_series_payload(query_params={"series": CENDREL}) == built
    assert len(asked) == 1, "no album is built from its songs"


def _store_cards(setup_url, scope, chosen, *params):
    """The gallery's stored cards of the chosen albums, as its publisher writes them."""
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into library.gallery_membership_headers (library_id, scope_key, source_generation, builder_version,"
            " revision, view_state, album_count, occurrence_count)"
            " select state.library_id, %s, state.generation, 'test', repeat('0', 64), '{}'::jsonb, 0, 0"
            " from library.gallery_projection_state state on conflict do nothing", (scope,))
        connection.execute(
            "insert into library.gallery_membership_entries (library_id, scope_key, artist_id, album_key, artist_sort,"
            " artist_display, album_year, album_sort, payload)"
            " select albums.library_id, %s, 'name:x', albums.album_key, array['x'], 'x', 0, albums.title,"
            "        jsonb_build_object('album_id', albums.id, 'track_count', count(tracks.id),"
            "                           'total_duration_seconds', sum(tracks.duration_seconds)::integer)"
            " from library.local_albums albums join library.local_tracks tracks on tracks.album_id = albums.id"
            f" where {chosen} group by albums.id", (scope, *params))
