"""An album's original release year and, for a remix, its second year."""
from __future__ import annotations

from pathlib import Path

import pytest

from music_app.services.musicbrainz_original_year import album_years

MIGRATION = Path(__file__).resolve().parents[2] / "migrations" / "postgres" / "0280_add_album_original_years.sql"


def _years(first="1977-10-28", release=None, title="Fixture Album", secondary=(), group_title=None):
    group = {"first_release_date": first, "secondary_types": list(secondary), "title": group_title or title}
    return album_years(group, release, album_title=title)


def test_the_original_year_is_the_release_groups_first_release_year():
    assert _years() == (1977, None, None)


@pytest.mark.parametrize("release", [
    {"date": "1990", "title": "Fixture Album", "disambiguation": "CD"},
    {"date": "2011-03-14", "title": "Fixture Album", "disambiguation": "2011 remaster"},
    {"date": "2011", "title": "Fixture Album (Remastered)"},
    {"date": "2027-10-01", "title": "Fixture Album", "disambiguation": "50th anniversary super deluxe edition"},
    {"date": "2012", "title": "Fixture Album: Deluxe Edition"},
])
def test_any_other_edition_shows_the_original_year_alone(release):
    assert _years(release=release) == (1977, None, None)


@pytest.mark.parametrize("release", [
    {"title": "Fixture Album (Remixed)"}, {"title": "Fixture Album Remix"}, {"title": "Fixture Album: The Remixes"},
    {"title": "Fixture Album", "disambiguation": "2000 stereo remix"}])
def test_a_remixed_edition_shows_its_own_year_second(release):
    assert _years(release={"date": "2000-05", **release}) == (1977, 2000, "remix")


def test_an_edition_of_a_remix_release_group_is_a_remix():
    release = {"date": "2004", "title": "Fixture Album Mixes"}
    assert _years(first="1999-06", secondary=["Remix"], title="Fixture Album Mixes", release=release) \
        == (1999, 2004, "remix")
    assert _years(first="1999-06", secondary=["Remix"], title="Fixture Album Mixes") == (1999, None, None)


def test_a_year_named_beside_the_remix_wins_over_the_release_date():
    release = {"date": "2012-01-01", "title": "Fixture Album", "disambiguation": "2011 remix"}
    assert _years(release=release) == (1977, 2011, "remix")


def test_only_the_chosen_edition_makes_it_a_remix_never_the_local_title():
    assert _years(title="Fixture Album (Remixed)") == (1977, None, None)
    assert _years(title="Fixture Album (Remixed)", release={"date": "2000", "title": "Fixture Album"}) == (1977, None, None)


def test_a_second_year_equal_to_or_before_the_original_is_not_shown():
    assert _years(release={"date": "1977-11", "title": "Fixture Album (Remixed)"}) == (1977, None, None)
    assert _years(release={"date": "1970", "title": "Fixture Album (Remixed)"}) == (1977, None, None)


@pytest.mark.parametrize("word", ["Remixture", "Premix"])
def test_only_whole_remix_words_count(word):
    assert _years(release={"date": "2011", "title": f"Fixture {word}"}) == (1977, None, None)


def test_a_compilation_has_its_own_first_year():
    assert _years(first="1985", secondary=["Compilation"], release={"date": "1994", "title": "Fixture Album"}) \
        == (1985, None, None)


def test_the_tags_year_plays_no_part():
    # Whatever the files say, earlier or later: the row stored for an album of either kind of group.
    from datetime import datetime, timezone

    from music_app.services import musicbrainz_release_identity_postgres as storage

    group = "11111111-1111-4111-8111-111111111111"
    for kinds in ([], ["Compilation"]):
        groups = {group: {"id": group, "first_release_date": "1983", "secondary_types": kinds, "title": "Fixture Album"}}
        for tagged in (1969, 1983, 1994, None):
            album = {"local_album_id": 7, "local_title": "Fixture Album", "local_year": tagged,
                     "state": "release_group", "release_group_mbid": group}
            row = storage._album_row(album, groups, {}, datetime(2026, 12, 22, tzinfo=timezone.utc))
            assert (row["original_year"], row["edition_year"]) == (1983, None)


def test_a_group_joining_the_album_with_another_dates_neither():
    assert _years(first="1993", title="Fixture Album", group_title="Fixture Album / Second Album") == (None, None, None)


def test_no_first_release_date_gives_nothing():
    assert _years(first=None, release={"date": "2011", "title": "Fixture Album (Remixed)"}) == (None, None, None)


def test_the_migration_adds_the_three_year_columns_only():
    sql = " ".join(MIGRATION.read_text(encoding="utf-8").lower().split())
    assert sql.startswith("-- depends on: 0190_create_musicbrainz_release_identity.sql")
    for column in ("original_year smallint", "edition_year smallint", "edition_kind text"):
        assert f"add column if not exists {column}" in sql
    assert "edition_kind in ('remaster', 'remix')" in sql
    assert "(edition_year is null) = (edition_kind is null)" in sql
    assert "update " not in sql and "insert into" not in sql, "no backfill"


def test_the_matchers_album_row_carries_the_years():
    from datetime import datetime, timezone

    from music_app.services import musicbrainz_release_identity_postgres as storage

    group = "11111111-1111-4111-8111-111111111111"
    release = "22222222-2222-4222-8222-222222222222"
    groups = {group: {"id": group, "first_release_date": "1977-10-28"}}
    releases = {release: {"id": release, "date": "2011-03-14", "title": "Fixture Album",
                          "disambiguation": "2011 remix"}}
    album = {"local_album_id": 7, "local_title": "Fixture Album", "local_year": 2011, "state": "release",
             "release_group_mbid": group, "release_mbid": release}
    row = storage._album_row(album, groups, releases, datetime(2026, 12, 12, tzinfo=timezone.utc))
    assert (row["original_year"], row["edition_year"], row["edition_kind"]) == (1977, 2011, "remix")

    unresolved = storage._album_row({"local_album_id": 8, "state": "unresolved", "diagnostic": "title_only"},
                                    groups, releases, datetime(2026, 12, 12, tzinfo=timezone.utc))
    assert (unresolved["original_year"], unresolved["edition_year"], unresolved["edition_kind"]) == (None, None, None)


def test_the_album_upsert_stores_and_refreshes_the_years():
    from music_app.services.musicbrainz_release_identity_postgres import _REPLACE_ALBUMS

    sql = " ".join(_REPLACE_ALBUMS.split())
    assert "original_year smallint, edition_year smallint, edition_kind text" in sql
    for column in ("original_year", "edition_year", "edition_kind"):
        assert f"{column} = excluded.{column}" in sql


def test_the_matchers_album_outcome_keeps_the_tag_year():
    from music_app.services.musicbrainz_release_identity import _unresolved

    assert _unresolved({"id": 3, "title": "Fixture Album", "year": 1990}, "title_only")["local_year"] == 1990


def test_a_manual_decision_gets_only_its_years_written():
    import json

    from music_app.services import musicbrainz_release_identity_postgres as storage

    class Connection:
        def __init__(self):
            self.calls = []

        def execute(self, sql, params):
            self.calls.append((sql, params))

            class Rows:
                def fetchall(self_inner):
                    return [{"library_id": 1, "album_key": "a", "album_title": "Fixture Album",
                             "first_release_date": "1977", "group_title": "Fixture Album",
                             "secondary_types": ["Remix"], "release_date": "2011",
                             "release_title": "Fixture Album", "release_disambiguation": None}]
            return Rows()

    connection = Connection()
    storage._store_manual_years(connection, [5])
    (select_sql, select_params), (update_sql, update_params) = connection.calls
    assert "decision.decision_source = 'manual'" in select_sql and select_params == {"album_ids": [5]}
    assignments = " ".join(update_sql.split()).split(" set ", 1)[1].split(" from ", 1)[0]
    assert assignments == ("original_year = rows.original_year, edition_year = rows.edition_year, "
                           "edition_kind = rows.edition_kind")
    assert "decision.decision_source = 'manual'" in update_sql
    assert json.loads(update_params["rows"]) == [{"library_id": 1, "album_key": "a", "original_year": 1977,
                                                  "edition_year": 2011, "edition_kind": "remix"}]


@pytest.mark.parametrize("group_title", ["Cookin' / Relaxin'", "Cookin' + Relaxin'", "Relaxin' / Cookin'"])
def test_a_two_in_one_group_gives_no_original_year(group_title):
    assert _years(first="2008", title="Cookin'", group_title=group_title) == (None, None, None)


def test_an_album_titled_with_a_slash_keeps_its_own_groups_year():
    title = "Fixture / Album"
    assert _years(first="1977", title=title, group_title=title) == (1977, None, None)


EDITION_MIGRATION = MIGRATION.parent / "0435_allow_musicbrainz_named_edition_kind.sql"


def test_the_edition_migration_only_widens_the_kind_check():
    sql = " ".join(EDITION_MIGRATION.read_text(encoding="utf-8").lower().split())
    assert sql.startswith("-- depends on: 0280_add_album_original_years.sql")
    assert "edition_kind in ('remaster', 'remix', 'edition')" in sql
    assert "update " not in sql and "insert into" not in sql and "delete from" not in sql, "no data change"
