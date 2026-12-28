"""One local edition of each album a series lists (migration 0957), on real isolated PostgreSQL: the count, the gallery,
the search by the series' name and the album page follow one rule, and the other edition takes over when it must.

Each test owns an isolated database reset to the prepared baseline.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from music_app.services import series_tree_projection
from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository, _album_musicbrainz_series
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_series_postgres import NOW, VIEW_STATE, _database

MIGRATION = (Path(__file__).resolve().parents[2]
             / "migrations/postgres/0957_show_one_edition_of_an_album_in_a_series.sql")
LIST, OTHER_LIST = "00000000-0000-4000-8000-00000000c001", "00000000-0000-4000-8000-00000000c002"
GROUP, OTHER_GROUP = "00000000-0000-4000-8000-00000000c011", "00000000-0000-4000-8000-00000000c012"
NORTH_RELEASE, SOUTH_RELEASE = "00000000-0000-4000-8000-00000000c021", "00000000-0000-4000-8000-00000000c022"
LIST_NAME = "Example Press: The 100 Greatest Harbour Albums"
SONGS = ["Harbour Lights", "Slow Tide", "Copper Bell", "Night Ferry", "Lantern Row", "Salt and Rope"]
SOUTH_SONGS = [*SONGS[:3], "Paper Boats"]


class Library:
    def __init__(self, monkeypatch):
        self.url, self.id = _database(monkeypatch)
        with self.connect() as connection:
            self.artist = connection.execute(
                "insert into library.local_artists (library_id, artist_key, name, sort_name, metadata)"
                " values (%s, 'anchors', 'The Quiet Anchors', 'Quiet Anchors', '{}'::jsonb) returning id",
                (self.id,)).fetchone()["id"]
            for mbid, title in ((GROUP, "Harbour Lights"), (OTHER_GROUP, "Winter Quay")):
                connection.execute("insert into integration.musicbrainz_release_groups (mbid, title,"
                                   " first_release_date, refreshed_at) values (%s, %s, '1971-04-15', %s)",
                                   (mbid, title, NOW))
            for mbid, date in ((NORTH_RELEASE, "2002-08-01"), (SOUTH_RELEASE, "1971-04-15")):
                connection.execute("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title,"
                                   " release_date, refreshed_at) values (%s, %s, 'Harbour Lights', %s, %s)",
                                   (mbid, GROUP, date, NOW))
            for mbid, name in ((LIST, LIST_NAME), (OTHER_LIST, "Quay Sessions")):
                connection.execute("insert into integration.musicbrainz_series (mbid, name, series_type, refreshed_at)"
                                   " values (%s, %s, 'Release group series', %s)", (mbid, name, NOW))
            for group, number in ((GROUP, 7), (OTHER_GROUP, 8)):
                connection.execute("insert into integration.musicbrainz_release_group_series (release_group_mbid,"
                                   " series_mbid, ordering_number, ordering_key) values (%s, %s, %s, %s)",
                                   (group, LIST, str(number), number))

    def connect(self):
        return isolatedPostgres._connect(self.url)

    def album(self, key, title, songs, *, edition=None, group=GROUP, release=None, source=None):
        with self.connect() as connection:
            album_id = connection.execute(
                "insert into library.local_albums (library_id, artist_id, album_key, title, release_year, metadata)"
                " values (%s, %s, %s, %s, 1971, jsonb_strip_nulls(jsonb_build_object("
                " 'album_artist', 'The Quiet Anchors', 'edition', %s::text,"
                " 'root_provenance', case when %s::text is not null"
                "                         then jsonb_build_object('primary_category', %s::text) end))) returning id",
                (self.id, self.artist, key, title, edition, source, source)).fetchone()["id"]
            connection.execute("insert into library.local_album_featured_artists (library_id, album_id, artist_id,"
                               " featured_kind) values (%s, %s, %s, 'owner')", (self.id, album_id, self.artist))
            for number, song in enumerate(songs, start=1):
                track = connection.execute(
                    "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
                    " track_number, duration_seconds, metadata) values (%s, %s, %s, %s, %s, 1, %s, 200, '{}'::jsonb)"
                    " returning id", (self.id, album_id, self.artist, f"{key}-{number}", song, number)).fetchone()["id"]
                connection.execute("insert into library.local_track_files (track_id, private_path) values (%s, %s)",
                                   (track, f"C:\\Fixture\\{key}\\{number:02d}.flac"))
            if group:
                connection.execute(
                    "insert into library.local_album_musicbrainz_releases (library_id, album_key, state,"
                    " release_group_mbid, release_mbid, decision_source, matcher_version, observed_at)"
                    " values (%s, %s, %s, %s, %s, 'automatic', 2, %s)",
                    (self.id, key, "release" if release else "release_group", group, release, NOW))
        return album_id

    def run(self, sql, *params):
        with self.connect() as connection:
            return connection.execute(sql, params)

    def value(self, sql, *params):
        with self.connect() as connection:
            return next(iter(connection.execute(sql, params).fetchone().values()))

    def north(self, **changes):
        return self.album("north", "Harbour Lights (North Version)", SONGS,
                          **{"edition": "North Version", "release": NORTH_RELEASE, **changes})

    def south(self, **changes):
        return self.album("south", "Harbour Lights", SOUTH_SONGS,
                          **{"release": SOUTH_RELEASE, **changes})

    def browse(self):
        with self.connect() as connection:
            while (step := series_tree_projection.backfill_batch(connection, observed_at=NOW)) \
                    and not step["completed"]:
                pass
        return PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": self.url},
                                               connect=lambda _url: isolatedPostgres._connect(self.url))

    def store_original(self, songs=SONGS, group=GROUP):
        from music_app.services.musicbrainz_release_identity_postgres import (
            MusicBrainzReleaseIdentityPostgresRepository)

        MusicBrainzReleaseIdentityPostgresRepository(
            {"ALBUM_HAVEN_APP_DATABASE_URL": self.url},
            connect=lambda _url: isolatedPostgres._connect(self.url)).store_group_originals(
            {group: {"release_mbid": NORTH_RELEASE, "tracks": [[1, number, song, 200_000]
                                                               for number, song in enumerate(songs, start=1)]}},
            observed_at=NOW)


def _expect_shown(library, *keys, series=LIST, name=LIST_NAME, unseen=()):
    """The tree's count, the gallery, the search by the series' name and every album's page name these editions
    (``unseen``: an album that has no page to open)."""
    browse = library.browse()
    counts = {item["mbid"]: item["count"] for item in browse.build_series_tree(query_params={})["series_sidebar"]}
    assert counts.get(series, 0) == len(keys)
    payload = browse.build_series_payload(query_params={"series": series})
    assert [album["key"] for group in payload["artist_groups"] for album in group["albums"]] == list(keys)
    assert payload["album_count"] == len(keys)
    assert {row["album_key"] for row in browse._load_search_rows(name, VIEW_STATE)} == set(keys)
    with library.connect() as connection:
        albums = connection.execute("select id, album_key from library.local_albums").fetchall()
        named = {row["album_key"] for row in albums
                 if series in {item["mbid"] for item in _album_musicbrainz_series(connection, row["id"])}}
    assert named - set(unseen) == set(keys)


@pytest.fixture
def library(monkeypatch):
    return Library(monkeypatch)


def test_two_editions_of_one_listed_album_are_listed_once_everywhere(library):
    library.north()
    library.south()
    library.album("quay", "Winter Quay", SONGS[:2], group=OTHER_GROUP)
    _expect_shown(library, "south", "quay")
    # Both editions stay in the library, found by their own title.
    found = {row["album_key"] for row in library.browse()._load_search_rows("harbour lights", VIEW_STATE)}
    assert {"north", "south"} <= found


def test_the_edition_nearest_to_the_original_is_shown_not_the_one_matched_to_an_earlier_release(library):
    library.south()
    library.north()
    library.store_original()
    _expect_shown(library, "north")


def test_an_original_that_becomes_known_changes_the_edition_and_the_same_one_again_marks_nothing(library):
    library.north()
    library.south()
    _expect_shown(library, "south")
    library.store_original()
    _expect_shown(library, "north")
    library.store_original()
    assert library.value("select count(*) from library.series_tree_dirty_albums") == 0


def test_a_series_that_names_a_release_keeps_that_releases_album_beside_a_list_that_shows_the_original(library):
    library.north()
    library.south()
    library.store_original()
    library.run("insert into integration.musicbrainz_release_series (release_mbid, series_mbid) values (%s, %s)",
                SOUTH_RELEASE, OTHER_LIST)
    library.run("insert into integration.musicbrainz_release_group_series (release_group_mbid, series_mbid)"
                " values (%s, %s)", GROUP, OTHER_LIST)
    _expect_shown(library, "south", series=OTHER_LIST, name="Quay Sessions")
    _expect_shown(library, "north")


@pytest.mark.parametrize("leaves, still, unseen", [
    (["delete from library.local_tracks where album_id = %s", "delete from library.local_albums where id = %s"], [], []),
    (["delete from library.local_album_musicbrainz_releases where album_key = 'north' and %s > 0"], [], []),
    (["update library.local_album_musicbrainz_releases set release_group_mbid = '" + OTHER_GROUP
      + "', release_mbid = null, state = 'release_group' where album_key = 'north' and %s > 0"], ["north"], []),
    (["delete from library.local_tracks where album_id = %s"], [], ["north"]),
    (["update library.local_albums set metadata = metadata || '{\"stray_duplicate_of\": \"x\"}'::jsonb where id = %s"],
     [], ["north"]),
], ids=["deleted", "unlinked", "matched to another album", "without songs", "a stray copy"])
def test_when_the_shown_edition_leaves_the_other_one_takes_its_place(library, leaves, still, unseen):
    library.south()
    north = library.north()
    library.store_original()
    _expect_shown(library, "north")
    for statement in leaves:
        library.run(statement, north)
    _expect_shown(library, "south", *still, unseen=unseen)


def test_the_page_and_the_search_show_the_other_edition_before_the_next_evaluation(library):
    south, north = library.south(), library.north()
    library.store_original()
    _expect_shown(library, "north")
    browse = library.browse()
    library.run("delete from library.local_tracks where album_id = %s", north)
    library.run("delete from library.local_albums where id = %s", north)
    with library.connect() as connection:
        assert [item["mbid"] for item in _album_musicbrainz_series(connection, south)] == [LIST]
    assert {row["album_key"] for row in browse._load_search_rows(LIST_NAME, VIEW_STATE)} == {"south"}


def test_a_better_edition_takes_over_when_it_arrives_or_gets_its_songs(library):
    south = library.south()
    library.store_original()
    _expect_shown(library, "south")
    north = library.north()
    _expect_shown(library, "north")
    # The other becomes the nearer one by its own songs.
    library.run("delete from library.local_tracks where album_id = %s and track_number > 2", north)
    _expect_shown(library, "south")
    assert south != north


def _listed_in(library, *sources):
    """What a view of these sources shows of the list: the tree's count, the gallery's and the name search's albums."""
    browse = library.browse()
    params = {"category": list(sources)}
    counts = {item["mbid"]: item["count"] for item in browse.build_series_tree(query_params=params)["series_sidebar"]}
    payload = browse.build_series_payload(query_params={**params, "series": LIST})
    albums = [album["key"] for group in (payload or {}).get("artist_groups", []) for album in group["albums"]]
    found = {row["album_key"] for row in browse._load_search_rows(LIST_NAME, {"visible_library_categories": list(sources)})}
    assert found == set(albums) and len(albums) == counts.get(LIST, 0)
    return albums


def test_a_view_without_the_shown_editions_source_shows_the_nearest_one_it_has(library):
    north = library.north(source="hoard")
    library.south()
    third = library.album("third", "Harbour Lights (Demo)", SOUTH_SONGS[:2], edition="Demo", source="new_arrivals")
    copy = library.album("copy", "Harbour Lights - Demo", SOUTH_SONGS[:2], edition="Demo", source="new_arrivals")
    library.store_original()
    _expect_shown(library, "north")
    views = {("hoard",): "north", ("main_library",): "south", ("new_arrivals",): "third",
             ("main_library", "hoard"): "north", ("main_library", "new_arrivals"): "south"}
    assert {sources: _listed_in(library, *sources) for sources in views} == {
        sources: [key] for sources, key in views.items()}
    assert library.value("select count(*) from library.series_tree_albums where album_id = %s", copy) == 0, \
        "never shown: its nearer copy has the same source"
    # The one between leaves: those behind it alone are shown where it was.
    library.run("delete from library.local_tracks where album_id = (select id from library.local_albums"
                " where album_key = 'south')")
    library.run("delete from library.local_albums where album_key = 'south'")
    assert _listed_in(library, "main_library", "new_arrivals") == ["third"]
    library.run("delete from library.local_tracks where album_id = %s", third)
    library.run("delete from library.local_albums where id = %s", third)
    assert _listed_in(library, "new_arrivals") == ["copy"]
    # The nearest one moves to another source.
    library.run("update library.local_albums set metadata = jsonb_set(metadata, '{root_provenance,primary_category}',"
                " '\"new_arrivals\"') where id = %s", north)
    assert _listed_in(library, "new_arrivals") == ["north"] and _listed_in(library, "hoard") == []


def test_two_copies_of_the_same_edition_show_one_and_the_other_after_it(library):
    first = library.album("north-a", "Harbour Lights (North Version)", SONGS, edition="North Version", release=NORTH_RELEASE)
    library.album("north-b", "Harbour Lights - North Version", SONGS, edition="North Version", release=NORTH_RELEASE)
    library.south()
    library.store_original()
    _expect_shown(library, "north-a")
    library.run("delete from library.local_tracks where album_id = %s", first)
    library.run("delete from library.local_albums where id = %s", first)
    _expect_shown(library, "north-b")


def test_the_groups_listed_twice_wait_for_their_original_until_it_is_stored(library):
    from music_app.services.musicbrainz_release_identity_postgres import MusicBrainzReleaseIdentityPostgresRepository

    repository = MusicBrainzReleaseIdentityPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": library.url}, connect=lambda _url: isolatedPostgres._connect(library.url))
    library.north()
    library.south()
    library.album("quay", "Winter Quay", SONGS[:2], group=OTHER_GROUP)
    library.browse()
    assert repository.due_group_originals(limit=20) == [GROUP], "an album listed once has nothing to choose"
    library.store_original([])
    assert repository.due_group_originals(limit=20) == [], "a group without a track list is not asked for again"


@pytest.mark.parametrize("albums", [3, 60])
def test_a_drain_sends_as_many_statements_for_many_editions_as_for_few(library, albums):
    for index in range(albums):
        library.album(f"copy-{index:02d}", f"Harbour Lights {index}", SONGS[:2], release=NORTH_RELEASE)
    library.browse()
    library.run("insert into library.series_tree_dirty_albums (library_id, album_id)"
                " select library_id, id from library.local_albums on conflict do nothing")
    statements = []
    with library.connect() as connection:
        execute = connection.execute
        connection.execute = lambda sql, *args, **kwargs: statements.append(str(sql)) or execute(sql, *args, **kwargs)
        assert series_tree_projection.drain(connection) == albums
    assert len(statements) <= 9
    assert library.value("select count(*) from library.series_tree_albums") == 1


def _one_time_mark():
    """The migration's own statement that marks the albums listed twice so far."""
    sql = MIGRATION.read_text(encoding="utf-8")
    start = sql.index("with same_place as materialized")
    return sql[start:sql.index(";", start)]


def _listed_before(library, albums):
    """``albums`` albums as an earlier version listed them: every twentieth in a list, the two editions of eleven
    release groups among them, and one place shared by two albums of different groups."""
    params = {"library": library.id, "artist": library.artist, "albums": albums, "now": NOW, "list": LIST}
    with library.connect() as connection:
        connection.execute(
            "insert into library.local_albums (library_id, artist_id, album_key, title, metadata)"
            " select %(library)s, %(artist)s, 'many-' || lpad(n::text, 6, '0'), 'Pier ' || n, '{}'::jsonb"
            " from generate_series(1, %(albums)s::int) n", params)
        # Albums 20 and 40, 60 and 80, up to 440 share a group.
        group = "md5('pier ' || case when n %% 20 = 0 and n <= 440 then (n / 20 + 1) / 2 else n + 1000 end)::uuid"
        connection.execute(
            "insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
            f" select distinct {group}, 'Pier', %(now)s::timestamptz from generate_series(1, %(albums)s::int) n", params)
        connection.execute(
            "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
            " decision_source, matcher_version, observed_at)"
            f" select %(library)s, 'many-' || lpad(n::text, 6, '0'), 'release_group', {group},"
            "        'automatic', 2, %(now)s from generate_series(1, %(albums)s::int) n", params)
        connection.execute("delete from library.series_tree_albums")
        connection.execute(
            "insert into library.series_tree_albums (library_id, album_id, series_mbid, categories, place_year,"
            " place_number, place_date, place_title, place_key)"
            " select albums.library_id, albums.id, %(list)s, '{}', '1971',"
            "        case when n <= 440 then (n / 20 + 1) / 2 when n <= 480 then 0 else n end, '1971',"
            "        albums.title, albums.album_key"
            " from generate_series(20, %(albums)s::int, 20) n join library.local_albums albums"
            "   on albums.library_id = %(library)s and albums.album_key = 'many-' || lpad(n::text, 6, '0')", params)
        connection.execute("delete from library.series_tree_dirty_albums")
    with library.connect() as connection:
        connection.autocommit = True
        for table in ("local_albums", "local_album_musicbrainz_releases", "series_tree_albums"):
            connection.execute(f"analyze library.{table}")


def _rows_read(node, relation):
    own = (node.get("Actual Rows", 0) + node.get("Rows Removed by Filter", 0)) * node.get("Actual Loops", 1) \
        if node.get("Relation Name") == relation else 0
    return own + sum(_rows_read(child, relation) for child in node.get("Plans", ()))


@pytest.mark.parametrize("albums", [1_500, 15_000])
def test_the_one_time_mark_reads_only_the_albums_that_share_a_place_and_marks_those_listed_twice(library, albums):
    _listed_before(library, albums)
    with library.connect() as connection:
        plan = connection.execute(f"explain (analyze, buffers, format json) {_one_time_mark()}").fetchone()["QUERY PLAN"]
        marked = [row["album_key"] for row in connection.execute(
            "select albums.album_key from library.series_tree_dirty_albums marks"
            " join library.local_albums albums on albums.id = marks.album_id order by 1").fetchall()]
    plan = (json.loads(plan) if isinstance(plan, str) else plan)[0]
    assert marked == [f"many-{n:06d}" for n in range(20, 441, 20)]
    # The 22 editions, and the two albums that only share a place.
    assert _rows_read(plan["Plan"], "local_albums") <= 24, json.dumps(plan)
    assert _rows_read(plan["Plan"], "local_album_musicbrainz_releases") <= 24, json.dumps(plan)
