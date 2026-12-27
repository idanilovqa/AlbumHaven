"""Same-name artists split per album by their MusicBrainz artist (D2 item 3, approved b3-3).

Database-free rules, each with its negative: the split happens once in SQL (the 0192 view,
for ``per_album`` artists only), a split group is addressed by its label, and every other
artist's queries and rows stay as they were. The real-Postgres cases live in
test_isolated_postgres_live.py (test_live_*same_name* / *split*).
"""
from __future__ import annotations

import re
from types import SimpleNamespace

import pytest

from music_app.services import library_browse_postgres as browse


def _normalized(sql: str) -> str:
    return " ".join(sql.lower().split())


# Rule 1: every tree, gallery, selection, search and album-details query takes the split
# group from the one CTE, which reads only per_album artists' proven groups.

_SPLIT_QUERIES = {
    # The tree is counted from the published membership (0374), so both of its forms name the group.
    "gallery membership": browse._root_gallery_membership_sql,
    "changed albums' membership": lambda: browse._root_gallery_membership_sql(candidate_albums_only=True),
    "gallery page rows": browse._root_gallery_page_rows_sql,
    "selected artist": browse._selected_artist_sql,
    "selected artist preview": browse._selected_artist_preview_sql,
    "artist preview": browse._artist_preview_rows_sql,
    "search": browse._search_preview_sql,
    "album details": browse._album_detail_sql,
}


@pytest.mark.parametrize("name", list(_SPLIT_QUERIES))
def test_each_browse_query_reads_the_split_groups_once_through_the_per_album_cte(name):
    sql = _normalized(_SPLIT_QUERIES[name]())
    assert sql.count("split_album_groups as materialized") == 1
    # The 0192 view is never read here: the planner builds it over every album (~60 ms a
    # query on a full library). The CTE reads only per_album artists' albums instead.
    assert "library.local_album_artist_groups" not in sql
    assert "split_match.state = 'per_album'" in _normalized(browse._split_album_groups_cte_sql())
    assert "left join split_album_groups artist_group" in sql
    # Album details keep the tag as the album's artist; their header label comes from
    # _album_musicbrainz_artist, and only the artist projection here follows the group.
    assert ("artist_group.group_label" in sql) is (name != "album details")


def test_album_details_name_the_group_of_a_proven_split_album_only():
    mbid = "6b1f0c2e-1111-4000-8000-000000000001"
    split = _Connection([{"artist": {"mbid": mbid, "canonical_name": "Avelok",
                                     "tag_differs": False, "group_label": "Avelok (Poland)"}}])
    matched = _Connection([{"artist": {"mbid": mbid, "canonical_name": "Avlen",
                                       "tag_differs": False, "group_label": None}}])
    assert browse._album_musicbrainz_artist(split, 1)["group_label"] == "Avelok (Poland)"
    assert "group_label" not in browse._album_musicbrainz_artist(matched, 2)
    sql = _normalized(split.sql[0])
    # The tree's own labels, read for the album's artist only, never the whole 0192 view.
    assert "split_match.state = 'per_album'" in sql
    assert "split_match.local_artist_id = (select artist_id from library.local_albums where id = %(album_id)s)" in sql
    assert "library.local_album_artist_groups" not in sql


def test_a_matched_artist_is_never_split_and_undecided_albums_keep_the_plain_name():
    cte = _normalized(browse._split_album_groups_cte_sql())
    # Only per_album artists; 'matched' (one identity) never enters the CTE.
    assert "state = 'per_album'" in cte and "'matched'" not in cte
    # Undecided albums (no certain identity) and identities MusicBrainz has no artist for are
    # left out (inner joins), so they keep the local name; the live test compares the view.
    assert "join library.local_album_artist_identities identities" in cte
    assert "join integration.musicbrainz_artists remote on remote.mbid = proven.artist_mbid" in cte
    for factory in (browse._root_gallery_membership_sql, browse._selected_artist_sql):
        assert re.search(r"coalesce\(artist_group\.group_label, [a-z_.]+\) as artist_name", _normalized(factory()))


def test_the_tree_groups_a_split_name_per_label_and_the_album_details_show_the_group():
    # The published tree (0374) counts one row per artist id and name the membership gives.
    rows = [{"artist_id": 7, "artist_name": name, "album_id": number, "album_key": name, "album_title": name,
             "album_release_year": 2001, "featured_kind": "owner"}
            for number, name in enumerate(("Avelok (Poland)", "Avelok (Spain)"), 1)]
    snapshot = browse._prepare_root_gallery_snapshot(rows, [], {}, browse._root_sidebar_view_state({}))
    assert len({row["artist_id"] for row in snapshot["ordered"]}) == 2
    assert {row["artist_name"] for row in snapshot["ordered"]} == {"Avelok (Poland)", "Avelok (Spain)"}


def test_a_proven_group_takes_its_own_musicbrainz_artist_and_skips_the_identity_list():
    joins = _normalized(browse._artist_musicbrainz_projection_joins_sql(
        library_id="rows.library_id", artist_id="rows.artist_id", album_id="rows.album_id"))
    columns = _normalized(browse._artist_musicbrainz_projection_columns_sql())
    assert "coalesce(artist_match.artist_mbid, artist_group.artist_mbid)::text as artist_mbid" in columns
    assert "keyed.mbid = coalesce(artist_match.artist_mbid, artist_group.artist_mbid)" in joins
    assert "artist_match.state = 'matched'" in joins, "a matched artist keeps its own match"
    assert "and artist_group.artist_mbid is null" in joins, "only undecided rows list the identities"


# Rule 2: a split group is addressed by its label; the selection loads its local name and
# keeps only the label's albums. "Avelok", "Avelok (Poland)" and "Avelok (Spain)" stay apart.

def test_a_split_label_names_its_possible_local_names():
    assert browse._split_label_base_keys("Avelok (Poland)") == ["avelok"]
    assert browse._split_label_base_keys("Alder Keeper (US band, 1964-1975)") == ["alder keeper"]
    assert browse._split_label_base_keys("Foo (Live) (Japan)") == ["foo", "foo (live)"]
    assert browse._split_label_base_keys("Avlen") == []
    assert browse._split_label_base_keys("(Hed) P.E.") == []


def test_a_label_selection_also_loads_its_local_name_and_a_plain_one_loads_nothing_else():
    assert browse._selected_artist_query_keys(["Avelok (Poland)"]) == (
        ["avelok (poland)", "avelok"], {"avelok (poland)"}, {"avelok"})
    assert browse._selected_artist_query_keys(["Avelok", "Avelok (Spain)"]) == (
        ["avelok", "avelok (spain)"], {"avelok", "avelok (spain)"}, set())
    assert browse._selected_artist_query_keys(["Avlen", "Avlen"]) == (["avlen", "avlen"], {"avlen"}, set())


_ROWS = [
    {"artist_id": 7, "artist_name": "Avelok (Poland)", "artist_group_label": "Avelok (Poland)", "album_key": "hunt"},
    {"artist_id": 7, "artist_name": "Avelok (Spain)", "artist_group_label": "Avelok (Spain)", "album_key": "sol"},
    {"artist_id": 7, "artist_name": "Avelok", "artist_group_label": None, "album_key": "open"},
]


def test_a_split_label_keeps_only_its_albums_and_the_plain_name_only_the_undecided():
    poland = browse._selected_split_group_rows(_ROWS, {"avelok (poland)"}, {"avelok"})
    plain = browse._selected_split_group_rows(_ROWS, {"avelok"}, set())
    assert [row["album_key"] for row in poland] == ["hunt"]
    assert [row["album_key"] for row in plain] == ["open"]


def test_rows_of_an_artist_nobody_splits_pass_unchanged():
    rows = [{"artist_name": "Avlen", "album_key": "angels"}, {"artist_name": "Avlen", "album_key": "holy"}]
    assert browse._selected_split_group_rows(rows, {"avlen"}, set()) == rows


class _Connection:
    def __init__(self, rows):
        self.rows, self.sql, self.params = rows, [], []

    def execute(self, sql, params=None, **_options):
        if sql == browse._PAGE_ARTIST_FACTS_SQL:  # the artist of the labelled rows is split, any other is not
            split = any(row.get("artist_group_label") for row in self.rows)
            return SimpleNamespace(fetchall=lambda: [{"artist_id": 7, "split": True, **dict.fromkeys(
                browse._ARTIST_FACT_COLUMNS)}] if split else [])
        if params is not None:  # not the planner setting around a large statement
            self.sql.append(sql)
            self.params.append(params)
        return self

    def fetchall(self):
        return list(self.rows)


@pytest.mark.parametrize("loader", ["_load_selected_artist_rows", "_load_selected_artist_preview_rows",
                                    "_load_artist_preview_rows"])
def test_every_selection_loader_resolves_a_label_and_leaves_plain_requests_as_they_were(loader):
    repository = browse.PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"})
    view_state = browse._root_sidebar_view_state({})
    split = _Connection(_ROWS)
    rows = getattr(repository, loader)(["Avelok (Poland)"], view_state, connection=split)
    assert split.params[0]["artist_keys"] == ["avelok (poland)", "avelok"]
    assert [row["album_key"] for row in rows] == ["hunt"]
    assert "split_album_groups" in split.sql[0], "the labels come from the split block"

    unsplit_rows = [{"artist_name": "Avlen", "album_key": "angels"}]
    unsplit = _Connection(unsplit_rows)
    assert getattr(repository, loader)(["Avlen"], view_state, connection=unsplit) == unsplit_rows
    assert unsplit.params[0]["artist_keys"] == ["avlen"]


def test_the_tree_start_keeps_every_group_of_a_name_it_asked_for_by_local_name():
    repository = browse.PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"})
    connection = _Connection(_ROWS)
    rows = repository._load_selected_artist_preview_rows(
        ["Avelok"], browse._root_sidebar_view_state({}), keep_split_groups=True, connection=connection)
    assert [row["album_key"] for row in rows] == ["hunt", "sol", "open"]


# Rule 3: the gallery and tree group per label, and the stored projection is rebuilt once.

def test_the_gallery_snapshot_gives_each_label_its_own_tree_row_and_group():
    rows = [
        {"artist_id": 7, "artist_name": "Avelok (Poland)", "album_id": 1, "album_key": "avelok::hunt",
         "album_title": "Hunt", "album_release_year": 2017, "featured_kind": "owner"},
        {"artist_id": 7, "artist_name": "Avelok (Spain)", "album_id": 2, "album_key": "avelok::sol",
         "album_title": "Sol", "album_release_year": 2001, "featured_kind": "owner"},
        {"artist_id": 7, "artist_name": "Avelok", "album_id": 3, "album_key": "avelok::open",
         "album_title": "Open", "album_release_year": 2010, "featured_kind": "owner"},
        {"artist_id": 8, "artist_name": "Avlen", "album_id": 4, "album_key": "avlen::amber cry",
         "album_title": "Amber Cry", "album_release_year": 1993, "featured_kind": "owner"},
    ]
    snapshot = browse._prepare_root_gallery_snapshot(rows, [], {}, browse._root_sidebar_view_state({}))
    assert snapshot["sidebar"] == [
        {"artist": "Avelok", "artist_display": "Avelok", "count": 1},
        {"artist": "Avelok (Poland)", "artist_display": "Avelok (Poland)", "count": 1},
        {"artist": "Avelok (Spain)", "artist_display": "Avelok (Spain)", "count": 1},
        {"artist": "Avlen", "artist_display": "Avlen", "count": 1},
    ]
    assert len({row["artist_id"] for row in snapshot["ordered"]}) == 4


def test_the_stored_gallery_projection_is_rebuilt_for_the_split():
    from music_app.services.gallery_projection_postgres import BUILDER_VERSION

    assert BUILDER_VERSION == "root-gallery-v8"
