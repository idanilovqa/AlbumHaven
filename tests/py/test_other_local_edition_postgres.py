"""Whether the library holds another edition of an album (0766), on real isolated PostgreSQL: after each event that can
change it, the refresh leaves every album's flag as a fresh count says; a write that changes none of it marks nothing."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from music_app.services.musicbrainz_correction_display import project_correction_display
from music_app.services.musicbrainz_corrections_postgres import (
    _OTHER_EDITIONS_SQL, MusicBrainzCorrectionsPostgresRepository)
from music_app.services.musicbrainz_enrichment_postgres import _transaction
from tests.e2e.support import isolatedPostgres
from tests.py.test_empty_local_album_retirement_live import _two_track_album
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_musicbrainz_artist_migration_postgres import _dedicated_database_urls_or_skip
from tests.py.test_musicbrainz_release_identity_postgres import NOW, _seed

HARBOR = "00000000-0000-4000-8000-0000000000b7"
CEDAR = "00000000-0000-4000-8000-0000000000b8"
FIRST, DELUXE, OTHER = (f"00000000-0000-4000-8000-0000000000c{n}" for n in (6, 7, 8))
MIGRATION = Path(__file__).resolve().parents[2] / "migrations/postgres/0766_flag_albums_with_another_local_edition.sql"
BY_KEY = MIGRATION.with_name("0776_count_other_local_editions_by_key.sql")
DISCOGS = MIGRATION.with_name("0777_place_and_join_editions_known_only_from_discogs.sql")
PER_ALBUM = MIGRATION.with_name("0779_look_for_other_editions_once_per_album_of_new_files.sql")
PER_STATEMENT = MIGRATION.with_name("0933_look_for_other_editions_once_per_statement_of_new_albums.sql")
ONCE_READ = MIGRATION.with_name("0947_read_an_album_once_when_its_release_is_saved.sql")

# The rule again, over the whole library and without the functions that keep the flag.
FRESH = """
    with albums as (
      select albums.id, albums.album_key, albums.artist_id, lower(btrim(albums.title)) as title,
             lower(btrim(coalesce(albums.metadata ->> 'edition', ''))) as edition,
             decision.release_group_mbid as release_group, decision.release_mbid as release,
             discogs.id as discogs_release, discogs.master_id as discogs_master
      from library.local_albums albums
      left join library.local_album_musicbrainz_releases decision
        on decision.album_key = albums.album_key and decision.state = 'release'
       and (decision.certainty_tier is null or decision.decision_source = 'manual')
      left join library.local_album_discogs_releases kept on kept.album_key = albums.album_key
      left join library.local_album_discogs_lookups lookups
        on lookups.album_key = albums.album_key and lookups.state = 'found'
      left join integration.discogs_releases discogs
        on discogs.id = coalesce(kept.discogs_release_id, lookups.discogs_release_id)
       and albums.album_key not in (select album_key from library.local_album_musicbrainz_releases where state = 'release')
      where albums.id in (select tracks.album_id from library.local_tracks tracks
                          join library.local_track_files files on files.track_id = tracks.id
                          where not files.scan_cache_stale
                          union all
                          select tracks.album_id from library.local_tracks tracks
                          join library.cue_track_segments segments on segments.track_id = tracks.id)
    )
    select one.album_key from albums one join albums other on other.id <> one.id and (
      one.release_group = other.release_group and one.release <> other.release
      or (one.release is null or other.release is null) and case
           when one.discogs_release = other.discogs_release then false
           when one.discogs_master is not null and other.discogs_master is not null
           then one.discogs_master = other.discogs_master
           else one.artist_id = other.artist_id and one.title = other.title and one.edition <> other.edition end)
    group by one.album_key order by one.album_key
"""


@pytest.fixture
def library(monkeypatch):
    """rel-cedar and rel-harbor of one artist, rel-else and rel-none of others, each with files; nothing marked."""
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    _setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)

    def run(sql, *parameters):
        with isolatedPostgres._connect(setup_url) as connection:
            cursor = connection.execute(sql, parameters)
            return cursor.fetchall() if cursor.description else []

    run("insert into library.library_roots (library_id, root_path, root_kind, is_active)"
        " select library_id, 'fixture-root', 'main_library', true from library.local_albums limit 1")
    run("insert into library.local_track_files (track_id, library_root_id, private_path, metadata)"
        " select tracks.id, (select max(id) from library.library_roots), 'fixture-root/' || tracks.track_key,"
        " '{}'::jsonb from library.local_tracks tracks")
    repository = MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url}, connect=isolatedPostgres._connect, on_change=lambda *_args: None)
    run("truncate library.musicbrainz_correction_refresh_marks")

    class Library:  # What a test does with it.
        pass

    library = Library()
    library.run, library.repository, library.url = run, repository, setup_url
    library.marks = lambda: run("select count(*) as n from library.musicbrainz_correction_refresh_marks")[0]["n"]

    def flagged():
        """The flagged albums, after the refresh of what is marked; always those of a fresh count."""
        repository.refresh(observed_at=NOW)
        stored = [row["album_key"] for row in run(
            "select album_key from library.local_albums where other_local_edition order by album_key")]
        assert stored == [row["album_key"] for row in run(FRESH)]
        return stored

    library.flagged = flagged
    return library


def _match(library, album_key, group, release, *, tier=None, source="automatic"):
    library.run("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                " values (%s, 'Harbor Field', %s) on conflict do nothing", group, NOW)
    library.run("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit, media,"
                " refreshed_at) values (%s, %s, 'Harbor Field', '[]'::jsonb, '[]'::jsonb, %s) on conflict do nothing",
                release, group, NOW)
    library.run(
        "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
        " release_mbid, decision_source, matcher_version, observed_at, certainty_tier, uncertain_evidence)"
        " select library_id, album_key, 'release', %s, %s, %s, 14, %s, %s, %s::text[] from library.local_albums"
        " where album_key = %s on conflict (library_id, album_key) do update set state = 'release',"
        " release_group_mbid = excluded.release_group_mbid, release_mbid = excluded.release_mbid,"
        " decision_source = excluded.decision_source, certainty_tier = excluded.certainty_tier,"
        " uncertain_evidence = excluded.uncertain_evidence, diagnostic = null",
        group, release, source, NOW, tier, ["title"] if tier else None, album_key)


def _pair(library):
    _match(library, "rel-harbor", HARBOR, FIRST)
    _match(library, "rel-else", HARBOR, DELUXE)
    assert library.flagged() == ["rel-else", "rel-harbor"]


def _tag(library, album_key, *, title=None, edition=None):
    library.run("update library.local_albums set title = coalesce(%s, title),"
                " metadata = metadata || %s::jsonb where album_key = %s",
                title, json.dumps({} if edition is None else {"edition": edition}), album_key)


def _set_stale(library, album_key, stale):
    # The scan marks a file in its metadata; the column is generated from it.
    library.run("update library.local_track_files set metadata = jsonb_build_object('scan_cache',"
                " jsonb_build_object('stale', %s::boolean)) where track_id in (select tracks.id from"
                " library.local_tracks tracks join library.local_albums albums on albums.id = tracks.album_id"
                " where albums.album_key = %s)", stale, album_key)


def test_a_card_gets_its_edition_only_while_the_library_holds_another(library):
    def cards():
        payload = {"albums": [{"key": key, "name": "Quiet Harbour", "album_artist": "Example Band"}
                              for key in ("rel-else", "rel-harbor")]}
        project_correction_display({"ALBUM_HAVEN_APP_DATABASE_URL": library.url}, payload, connect=isolatedPostgres._connect)
        return [card.get("card_edition") for card in payload["albums"]]

    _tag(library, "rel-else", edition="Deluxe Edition")
    library.flagged()
    assert cards() == [None, None]
    _pair(library)
    assert cards() == ["Deluxe Edition", None]
    library.run("update library.local_albums set corrected_edition = '2011 Remaster' where album_key = 'rel-harbor'")
    assert cards() == ["Deluxe Edition", "2011 Remaster"]


def test_two_releases_of_one_group_are_editions_and_two_copies_of_one_are_not(library):
    _match(library, "rel-harbor", HARBOR, FIRST)
    assert library.flagged() == []
    _match(library, "rel-else", HARBOR, FIRST)
    assert library.flagged() == []
    _match(library, "rel-else", HARBOR, DELUXE)
    assert library.flagged() == ["rel-else", "rel-harbor"]
    _match(library, "rel-none", HARBOR, DELUXE)
    assert library.flagged() == ["rel-else", "rel-harbor", "rel-none"]


@pytest.mark.parametrize("leave", [
    lambda library: _match(library, "rel-else", HARBOR, FIRST),
    lambda library: _match(library, "rel-else", CEDAR, OTHER),
    lambda library: _match(library, "rel-else", HARBOR, DELUXE, tier="cautious"),
    lambda library: library.run("update library.local_album_musicbrainz_releases set state = 'release_group',"
                                " release_mbid = null where album_key = 'rel-else'"),
    lambda library: library.run("delete from library.local_album_musicbrainz_releases where album_key = 'rel-else'"),
    lambda library: library.run("delete from library.local_albums where album_key = 'rel-else'"),
    lambda library: _set_stale(library, "rel-else", True),
    lambda library: library.run("delete from library.local_track_files where track_id in (select tracks.id from"
                                " library.local_tracks tracks join library.local_albums albums on"
                                " albums.id = tracks.album_id where albums.album_key = 'rel-else')"),
    # Its songs join another album.
    lambda library: library.run("update library.local_tracks set album_id = (select id from library.local_albums"
                                " where album_key = 'rel-none') where album_id = (select id from"
                                " library.local_albums where album_key = 'rel-else')"),
], ids=["same release", "another group", "uncertain", "group only", "unlinked", "removed", "missing", "files gone",
        "merged"])
def test_an_album_that_stops_being_an_edition_leaves_the_other_unflagged(library, leave):
    _pair(library)
    leave(library)
    assert library.flagged() == []


def _discogs_pair(library):
    for release, album_key in ((900001, "rel-harbor"), (900002, "rel-else")):
        library.run("insert into integration.discogs_releases (id, master_id, title, refreshed_at)"
                    " values (%s, 800001, 'Harbor Field', now())", release)
        library.run("insert into library.local_album_discogs_lookups (library_id, album_key, state, discogs_release_id,"
                    " searched_signature, observed_at) select library_id, album_key, 'found', %s, 'x', now()"
                    " from library.local_albums where album_key = %s", release, album_key)


@pytest.mark.parametrize(("pair", "left"), [
    (_pair, "rel-harbor"), (_discogs_pair, "rel-harbor"),
    (lambda library: _tag(library, "rel-else", title="Amber Cedar", edition="Deluxe Edition"), "rel-cedar"),
], ids=["release group", "discogs master", "title"])
def test_an_album_emptied_and_removed_by_one_save_leaves_the_other_unflagged(library, pair, left):
    """As a tag save merges it: its songs move and the album they left is deleted in the same transaction."""
    library.run("update library.local_albums set artist_id = (select artist_id from library.local_albums"
                " where album_key = 'rel-cedar') where album_key = 'rel-else'")
    pair(library)
    assert library.flagged() == sorted([left, "rel-else"])
    with isolatedPostgres._connect(library.url) as connection, connection.transaction():
        connection.execute(
            "update library.local_tracks set album_id = (select id from library.local_albums where album_key = 'rel-none')"
            " where album_id = (select id from library.local_albums where album_key = 'rel-else')")
        connection.execute("delete from library.local_albums where album_key = 'rel-else'")
    assert library.flagged() == []


def test_a_missing_album_that_comes_back_is_an_edition_again(library):
    _pair(library)
    _set_stale(library, "rel-else", True)
    assert library.flagged() == []
    _set_stale(library, "rel-else", False)
    assert library.flagged() == ["rel-else", "rel-harbor"]


def test_a_release_chosen_by_hand_counts_whatever_the_matcher_thought(library):
    _match(library, "rel-harbor", HARBOR, FIRST)
    _match(library, "rel-else", HARBOR, DELUXE, tier="cautious")
    assert library.flagged() == []
    _match(library, "rel-else", HARBOR, DELUXE, tier="cautious", source="manual")
    assert library.flagged() == ["rel-else", "rel-harbor"]


def test_unmatched_albums_are_editions_by_their_own_edition_tags(library):
    _tag(library, "rel-harbor", title="AMBER cedar ", edition="Deluxe Edition")
    assert library.flagged() == ["rel-cedar", "rel-harbor"]
    # One matched, the other not: the tags still say it.
    _match(library, "rel-cedar", CEDAR, OTHER)
    assert library.flagged() == ["rel-cedar", "rel-harbor"]
    # Both matched for certain: only the releases count.
    _match(library, "rel-harbor", HARBOR, DELUXE)
    assert library.flagged() == []
    library.run("delete from library.local_album_musicbrainz_releases")
    assert library.flagged() == ["rel-cedar", "rel-harbor"]
    _tag(library, "rel-harbor", title="Harbor Field")
    assert library.flagged() == []


def test_a_title_alone_joins_no_albums(library):
    # Another artist's album of the same title, and an edition named only in the title.
    _tag(library, "rel-else", title="Amber Cedar", edition="Deluxe Edition")
    _tag(library, "rel-harbor", title="Amber Cedar (Deluxe Edition)")
    assert library.flagged() == []


def test_a_new_album_is_an_edition_once_it_has_files(library):
    library.run(
        "with album as (insert into library.local_albums (library_id, artist_id, album_key, title, release_year, metadata)"
        " select library_id, artist_id, 'rel-new', title, 2004, '{\"edition\": \"Remastered\"}'::jsonb"
        " from library.local_albums where album_key = 'rel-cedar' returning id, library_id, artist_id)"
        " insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number, track_number,"
        " duration_seconds, metadata) select library_id, id, artist_id, 'rel-new-1', 'Song 1', 1, 1, 200, '{}'::jsonb"
        " from album")
    assert library.flagged() == []
    library.run("insert into library.local_track_files (track_id, library_root_id, private_path,"
                " metadata) select id, (select max(id) from library.library_roots), 'fixture-root/rel-new-1',"
                " '{}'::jsonb from library.local_tracks where track_key = 'rel-new-1'")
    assert library.flagged() == ["rel-cedar", "rel-new"]


def test_a_new_album_cut_from_a_cue_sheet_is_an_edition_once_its_songs_are(library):
    """Its songs have no files of their own: the sheet's segments are what the library holds."""
    library.run(
        "with album as (insert into library.local_albums (library_id, artist_id, album_key, title, metadata)"
        " select library_id, artist_id, 'rel-cue', title, '{\"edition\": \"Remastered\"}'::jsonb"
        " from library.local_albums where album_key = 'rel-cedar' returning id, library_id, artist_id)"
        " insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number, track_number,"
        " metadata) select library_id, id, artist_id, 'rel-cue-' || place, 'Song', 1, place, '{}'::jsonb"
        " from album, generate_series(1, 2) place")
    assert library.flagged() == []
    library.run(
        "with root as (select id, library_id from library.library_roots order by id desc limit 1),"
        " program as (insert into library.cue_programs (library_id, library_root_id, source_kind, source_identity,"
        " source_bytes, revision_sha256, is_valid, is_active) select library_id, id, 'external', 'fixture-root/one.cue',"
        " 'x'::bytea, repeat('a', 64), true, true from root returning id),"
        " media as (insert into library.cue_media_sources (library_id, library_root_id, private_path)"
        " select library_id, id, 'fixture-root/one.flac' from root returning id)"
        " insert into library.cue_track_segments (track_id, program_id, media_source_id, program_ordinal, start_frame,"
        " end_frame, source_revision_sha256) select tracks.id, program.id, media.id, tracks.track_number,"
        " tracks.track_number * 1000, tracks.track_number * 1000 + 900, repeat('a', 64)"
        " from library.local_tracks tracks, program, media where tracks.track_key like 'rel-cue-%%'")
    assert library.flagged() == ["rel-cedar", "rel-cue"]


def _add_files(connection, songs):
    connection.execute(
        "insert into library.local_track_files (track_id, library_root_id, private_path, metadata)"
        " select id, (select max(id) from library.library_roots), 'fixture-root/' || track_key, '{}'::jsonb"
        f" from library.local_tracks where track_key like 'scan-%%' and track_number {songs}")


def _scan(library, albums):
    """Albums of ten songs without files, each an edition of rel-cedar by its tag."""
    library.run("insert into library.local_albums (library_id, artist_id, album_key, title, metadata)"
                " select library_id, artist_id, 'scan-' || number, title, jsonb_build_object('edition', 'Edition ' || number)"
                " from library.local_albums, generate_series(1, %s) number where album_key = 'rel-cedar'", albums)
    library.run("insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
                " track_number, metadata) select library_id, id, artist_id, album_key || '-' || place, 'Song', 1, place,"
                " '{}'::jsonb from library.local_albums, generate_series(1, 10) place where album_key like 'scan-%%'")
    library.run("truncate library.musicbrainz_correction_refresh_marks")


def test_the_files_a_scan_adds_are_looked_at_once_per_album_and_statement(library):
    _scan(library, 100)
    with isolatedPostgres._connect(library.url) as connection:
        with connection.transaction(force_rollback=True):
            _add_files(connection, "<= 10")
            marked = connection.execute(
                "select count(*) as n from library.musicbrainz_correction_refresh_marks").fetchone()["n"]
        with connection.transaction(force_rollback=True):
            connection.execute("create temporary table looked_at (album_id bigint) on commit drop")
            connection.execute(
                "create or replace function library.mark_local_albums_editions(p_album_ids bigint[]) returns void"
                " language sql security definer set search_path = pg_catalog"
                " as $$ insert into pg_temp.looked_at select unnest(p_album_ids) $$")
            looked = []
            for songs in ("<= 5", "> 5"):  # Two statements share every album.
                _add_files(connection, songs)
                looked.append(connection.execute(
                    "select count(*) as calls, count(distinct album_id) as albums from pg_temp.looked_at").fetchone())
                connection.execute("truncate pg_temp.looked_at")
    assert marked == 100
    assert [tuple(row.values()) for row in looked] == [(100, 100), (100, 100)]


def test_albums_whose_files_come_in_two_statements_are_flagged(library):
    _scan(library, 2)
    assert library.flagged() == []
    for songs in ("<= 5", "> 5"):
        with isolatedPostgres._connect(library.url) as connection:
            _add_files(connection, songs)
        assert library.flagged() == ["rel-cedar", "scan-1", "scan-2"]


# Per ten albums: 1 and 2 share a title and differ in edition; 3 and 4 share a release group; 5 and 6 share a Discogs
# master, 6 with a decision too; the rest have no partner.
_MANY_ALBUMS = (
    "insert into library.local_albums (library_id, artist_id, album_key, title, metadata)"
    " select library_id, artist_id, 'many-' || number, 'Many ' || case number %% 10 when 2 then number - 1 else number end,"
    " jsonb_build_object('edition', 'Edition ' || number)"
    " from library.local_albums, generate_series(1, %(count)s) number where album_key = 'rel-cedar'")
_MANY_DECISIONS = (
    "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
    " release_mbid, matcher_version, observed_at)"
    " select library_id, album_key, 'release', releases.release_group_mbid, releases.mbid, 14, now()"
    " from library.local_albums join integration.musicbrainz_releases releases"
    " on releases.mbid = md5('release ' || album_key)::uuid where album_key like 'many-%%'")


# One song with its file for each, in two statements.
_MANY_SONGS = (
    "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number, track_number,"
    " metadata) select library_id, id, artist_id, album_key || '-1', 'Song', 1, 1, '{}'::jsonb"
    " from library.local_albums where album_key like 'many-%%'")
_MANY_FILES = (
    "insert into library.local_track_files (track_id, library_root_id, private_path, metadata)"
    " select id, (select max(id) from library.library_roots), 'fixture-root/' || track_key, '{}'::jsonb"
    " from library.local_tracks where track_key like 'many-%%'")


def _many_references(connection, count):
    """The releases of _MANY_DECISIONS and, for the fifth and sixth of ten, a Discogs master."""
    connection.execute(
        "insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
        " select md5('group ' || number)::uuid, 'Many', now() from generate_series(1, %s) number", (count,))
    connection.execute(
        "insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit, media, refreshed_at)"
        " select md5('release many-' || number)::uuid,"
        " md5('group ' || case number %% 10 when 4 then number - 1 else number end)::uuid, 'Many', '[]'::jsonb, '[]'::jsonb,"
        " now() from generate_series(1, %s) number where number %% 10 <> 5", (count,))
    connection.execute(
        "insert into integration.discogs_releases (id, master_id, title, refreshed_at)"
        " select 900000 + number, 800000 + number / 10, 'Many', now() from generate_series(1, %s) number"
        " where number %% 10 in (5, 6)", (count,))


def _many_lookups(connection):
    connection.execute(
        "insert into library.local_album_discogs_lookups (library_id, album_key, state, discogs_release_id,"
        " searched_signature, observed_at) select library_id, album_key, 'found', releases.id, 'x', now()"
        " from library.local_albums join integration.discogs_releases releases"
        " on releases.id = 900000 + substr(album_key, 6)::int where album_key like 'many-%%'")


def _marked(connection):
    return sorted(row["album_key"] for row in connection.execute(
        "select distinct albums.album_key from library.musicbrainz_correction_refresh_marks marks"
        " join library.local_albums albums on albums.id = marks.album_id").fetchall())


def _with_partners(connection):
    """The many albums that have a partner, by the function the refresh reaches partners with."""
    return sorted(row["album_key"] for row in connection.execute(
        "select albums.album_key from library.local_albums albums"
        " left join library.local_album_musicbrainz_releases decision on decision.library_id = albums.library_id"
        " and decision.album_key = albums.album_key and decision.state = 'release'"
        " where albums.album_key like 'many-%%' and exists (select 1 from library.local_album_edition_partners("
        " albums.library_id, albums.id, albums.artist_id, albums.title, decision.release_group_mbid))").fetchall())


def test_many_files_and_decisions_of_one_statement_mark_the_albums_with_a_partner(library):
    with isolatedPostgres._connect(library.url) as connection, connection.transaction(force_rollback=True):
        _many_references(connection, 40)
        clear = "truncate library.musicbrainz_correction_refresh_marks"
        connection.execute(_MANY_ALBUMS, {"count": 40})
        connection.execute(_MANY_SONGS)
        connection.execute(clear)
        connection.execute(_MANY_FILES)
        by_title = _marked(connection)
        assert by_title == _with_partners(connection) == sorted(
            f"many-{ten + place}" for ten in range(0, 40, 10) for place in (1, 2))
        _many_lookups(connection)
        # What a new decision marks: its own album always, and what its Discogs match leaves behind.
        connection.execute("alter table library.local_album_musicbrainz_releases disable trigger user")
        for name in ("added", "discogs_overruled_added"):
            connection.execute(
                f"alter table library.local_album_musicbrainz_releases enable trigger local_album_releases_{name}")
        connection.execute(clear)
        connection.execute(_MANY_DECISIONS)
        marked = _marked(connection)
        partners = _with_partners(connection)
        decided = {row["album_key"] for row in connection.execute(
            "select album_key from library.local_album_musicbrainz_releases where album_key like 'many-%%'").fetchall()}
    assert sorted(f"many-{ten + place}" for ten in range(0, 40, 10) for place in (1, 2, 3, 4)) == [
        key for key in partners if int(key[5:]) % 10 in (1, 2, 3, 4)]
    assert {key for key in partners if int(key[5:]) % 10 != 5} <= decided <= set(marked)
    assert set(marked) - decided <= {f"many-{ten + 5}" for ten in range(0, 40, 10)}


@pytest.mark.parametrize("count", [20, 200])
def test_many_files_and_decisions_of_one_statement_are_looked_at_together(library, count):
    """However many rows a statement writes, no function is called for each of them; an album without songs has
    nothing to look at yet."""
    with isolatedPostgres._connect(library.url) as connection, connection.transaction(force_rollback=True):
        _many_references(connection, count)
        connection.execute("create temporary table called (name text) on commit drop")
        for name, arguments, returned in (
                ("mark_local_album_editions", "p_album_id bigint", "void"),
                ("mark_local_albums_editions", "p_album_ids bigint[]", "void"),
                ("mark_discogs_edition_left", "p_library_id bigint, p_album_key text, p_discogs_release_id bigint", "void")):
            connection.execute(
                f"create or replace function library.{name}({arguments}) returns {returned} language sql"
                f" security definer set search_path = pg_catalog as $$ insert into pg_temp.called values ('{name}') $$")
        for written in (_MANY_ALBUMS, _MANY_SONGS, _MANY_FILES, _MANY_DECISIONS):
            connection.execute(written, {"count": count})
        called = {row["name"]: row["calls"] for row in connection.execute(
            "select name, count(*) as calls from pg_temp.called group by name").fetchall()}
    # At the files; a new decision marks its album for the comparison whether it has a partner or not (0947).
    assert called == {"mark_local_albums_editions": 1}


@pytest.mark.parametrize("state, labelled", [("release", True), ("unresolved", False)])
def test_a_new_decision_marks_its_album_for_the_comparison_the_series_and_its_labels(library, state, labelled):
    def marked(connection, table):
        return [row["album_key"] for row in connection.execute(
            f"select distinct albums.album_key from library.{table} marks"
            " join library.local_albums albums on albums.id = marks.album_id").fetchall()]

    tables = ("musicbrainz_correction_refresh_marks", "series_tree_dirty_albums", "problematic_index_dirty_albums")
    with isolatedPostgres._connect(library.url) as connection, connection.transaction(force_rollback=True):
        _many_references(connection, 2)
        connection.execute(_MANY_ALBUMS, {"count": 2})
        for table in tables:
            connection.execute(f"delete from library.{table}")
        connection.execute(
            "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
            " release_mbid, diagnostic, matcher_version, observed_at) select library_id, album_key, %(state)s::text,"
            " case when %(state)s = 'release' then md5('group 1')::uuid end,"
            " case when %(state)s = 'release' then md5('release many-1')::uuid end,"
            " case when %(state)s <> 'release' then 'no_title_match' end, 14, now()"
            " from library.local_albums where album_key = 'many-1'", {"state": state})
        found = [marked(connection, table) for table in tables]
    assert found == [["many-1"], ["many-1"], ["many-1"] if labelled else []]


def test_the_changed_songs_of_one_album_mark_it_once(library):
    with isolatedPostgres._connect(library.url) as connection, connection.transaction(force_rollback=True):
        connection.execute(_MANY_ALBUMS, {"count": 1})
        connection.execute(
            "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
            " track_number, metadata) select library_id, id, artist_id, album_key || '-' || place, 'Song', 1, place,"
            " '{}'::jsonb from library.local_albums, generate_series(1, 3) place where album_key = 'many-1'")
        connection.execute("create temporary table called (album_id bigint) on commit drop")
        connection.execute(
            "create or replace function library.mark_relation_album_dirty(selected_library_id bigint,"
            " selected_album_id bigint, previous_key text default null) returns void language sql security definer"
            " set search_path = pg_catalog as $$ insert into pg_temp.called values (selected_album_id) $$")
        connection.execute("update library.local_tracks set title = 'Song again' where track_key like 'many-1-%%'")
        calls = connection.execute(
            "select count(*) as calls, count(distinct album_id) as albums from pg_temp.called").fetchone()
    assert (calls["calls"], calls["albums"]) == (1, 1)


@pytest.mark.parametrize("songs", [2, 40])
def test_songs_moved_in_one_statement_look_at_each_album_once(library, songs):
    """The album the songs left and the one they joined, however many songs moved."""
    with isolatedPostgres._connect(library.url) as connection, connection.transaction(force_rollback=True):
        connection.execute(_MANY_ALBUMS, {"count": 8})
        connection.execute(
            "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
            " track_number, metadata) select library_id, id, artist_id, album_key || '-' || number, 'Song', 1, number,"
            " '{}'::jsonb from library.local_albums, generate_series(1, %s) number where album_key = 'many-7'", (songs,))
        connection.execute("create temporary table called (album_id bigint) on commit drop")
        connection.execute("alter table library.local_tracks disable trigger user")
        connection.execute("alter table library.local_tracks enable trigger local_tracks_other_edition_moved")
        clear = "truncate library.musicbrainz_correction_refresh_marks"
        move = ("update library.local_tracks set album_id = (select id from library.local_albums where album_key = %s)"
                " where track_key like 'many-7-%%'")
        connection.execute(clear)
        connection.execute(move, ("many-1",))
        # many-1 has another edition here, many-2; the album left behind has none.
        assert _marked(connection) == ["many-1"]
        connection.execute(clear)
        connection.execute("update library.local_tracks set title = 'Sung' where track_key like 'many-7-%%'")
        assert _marked(connection) == []
        connection.execute(
            "create or replace function library.mark_local_album_editions(p_album_id bigint) returns void language sql"
            " security definer set search_path = pg_catalog as $$ insert into pg_temp.called values (p_album_id) $$")
        connection.execute(move, ("many-3",))
        looked = [row["album_key"] for row in connection.execute(
            "select albums.album_key from pg_temp.called join library.local_albums albums on albums.id = called.album_id"
            " order by 1").fetchall()]
    assert looked == ["many-1", "many-3"]


def test_new_titles_of_many_songs_read_no_table_for_the_editions(library):
    """The songs' trigger runs after every update of them; one that moves no song reads no row for it."""
    _scan(library, 300)
    with isolatedPostgres._connect(library.url) as connection:
        connection.execute("alter table library.local_tracks disable trigger user")
    retitle = "update library.local_tracks set title = title || ' (live)' where track_key like 'scan-%%'"
    without = _rows_read(library, lambda connection: connection.execute(retitle))
    with isolatedPostgres._connect(library.url) as connection:
        connection.execute("alter table library.local_tracks enable trigger local_tracks_other_edition_moved")
    assert _rows_read(library, lambda connection: connection.execute(retitle)) == without


def test_an_albums_new_key_asks_nothing_for_the_tables_that_hold_nothing_of_it(library):
    """The key's cascades reach every table of the album; those without a row of it run no query of their own."""
    with isolatedPostgres._connect(library.url) as connection, connection.transaction(force_rollback=True):
        connection.execute(_MANY_ALBUMS, {"count": 1})
        connection.execute("alter table library.local_albums disable trigger user")
        connection.execute("update library.local_albums set album_key = 'many-renamed' where album_key = 'many-1'")
        read = {row["name"] for row in connection.execute(
            "select relation::regclass::text as name from pg_locks where pid = pg_backend_pid()"
            " and locktype = 'relation'").fetchall()}
    assert "library.local_album_artist_identities" in read  # the cascade itself
    assert "library.local_artist_musicbrainz_matches" not in read


@pytest.mark.parametrize("write", [
    "update library.local_albums set last_seen_at = now(), metadata = metadata || '{\"genre\": \"Folk\"}'::jsonb",
    "update library.local_albums set title = title, artist_id = artist_id, release_year = 2001",
    "update library.local_track_files set last_seen_at = now(), metadata = metadata",
    "update library.local_album_musicbrainz_releases set observed_at = now(), signals = signals, state = state",
])
def test_a_write_that_changes_no_edition_and_no_presence_marks_nothing(library, write):
    _pair(library)
    library.run(write)
    assert library.marks() == 0


def test_an_album_with_no_partner_is_never_marked(library):
    _set_stale(library, "rel-none", True)
    _tag(library, "rel-none", title="Nothing Else", edition="Deluxe Edition")
    assert library.marks() == 0


def test_the_one_time_pass_marks_one_album_of_each_set_and_flags_them_all(library):
    _pair(library)
    _tag(library, "rel-none", title="Lone")
    library.run("update library.local_albums set other_local_edition = false")
    library.run("truncate library.musicbrainz_correction_refresh_marks")
    library.run("delete from library.musicbrainz_correction_refresh_runs")
    with isolatedPostgres._connect(library.url) as connection:
        for migration in (MIGRATION, BY_KEY, DISCOGS, PER_ALBUM, PER_STATEMENT, ONCE_READ):  # The first brings its own functions and triggers back.
            connection.execute(migration.read_text(encoding="utf-8"))
    run = "select total_albums, checked_albums, completed_at is not null as done" \
          " from library.musicbrainz_correction_refresh_runs where reason = 'local-editions'" \
          " and total_albums > 0"  # 0777 looks for its own albums and finds none.
    assert [tuple(row.values()) for row in library.run(run)] == [(1, 0, False)]
    assert library.flagged() == ["rel-else", "rel-harbor"]
    assert [tuple(row.values()) for row in library.run(run)] == [(1, 1, True)]


@pytest.mark.parametrize("sql", [
    _OTHER_EDITIONS_SQL,
    "select albums.id from library.local_albums albums where albums.artist_id = 1 and lower(btrim(albums.title)) = 'x'"
    " and %(album_ids)s::bigint[] is not null",
    "select 1 from library.local_album_musicbrainz_releases decision where decision.release_group_mbid ="
    f" '{HARBOR}'::uuid and decision.library_id = 1 and decision.state = 'release' and %(album_ids)s::bigint[] is not null",
], ids=["refresh", "by title", "by group"])
def test_the_flag_is_read_by_key(library, sql):
    with isolatedPostgres._connect(library.url) as connection, _transaction(connection):
        connection.execute("set local enable_seqscan = off")  # Shows a missing index whatever the table's size.
        plan = connection.execute("explain (format json) " + sql, {"album_ids": [1]}).fetchone()["QUERY PLAN"]
    assert "Seq Scan" not in json.dumps(plan)


READ_TABLES = ("local_albums", "local_tracks", "local_track_files", "cue_track_segments", "local_album_musicbrainz_releases")


def _grow(library, albums):
    """The library with `albums` more albums of ten songs, each matched to a release of a group of its own."""
    first = library.run("select count(*) as n from library.local_albums")[0]["n"]
    [last] = library.run("select (select max(id) from library.local_albums) as album,"
                         " (select max(id) from library.local_tracks) as track")
    with isolatedPostgres._connect(library.url) as connection:
        run = connection.execute
        for table in ("local_albums", "local_tracks", "local_track_files", "local_album_musicbrainz_releases"):
            run(f"alter table library.{table} disable trigger user")
        numbers = f"generate_series({first + 1}, {first + albums}) number"
        run("insert into library.local_albums (library_id, artist_id, album_key, title, metadata)"
            " select library_id, artist_id, 'grown-' || number, 'Grown ' || number, '{}'::jsonb"
            f" from library.local_albums, {numbers} where album_key = 'rel-none'")
        run("insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
            " track_number, metadata) select library_id, id, artist_id, album_key || '-' || place, 'Song', 1, place,"
            " '{}'::jsonb from library.local_albums, generate_series(1, 10) place where id > %s", (last["album"],))
        run("insert into library.local_track_files (track_id, library_root_id, private_path, metadata)"
            " select id, (select max(id) from library.library_roots), 'fixture-root/' || track_key, '{}'::jsonb"
            " from library.local_tracks where id > %s", (last["track"],))
        run("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
            f" select md5('group' || number)::uuid, 'Grown', now() from {numbers}")
        run("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit, media,"
            " refreshed_at) select md5('release' || number)::uuid, md5('group' || number)::uuid, 'Grown', '[]'::jsonb,"
            f" '[]'::jsonb, now() from {numbers}")
        run("insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
            " release_mbid, decision_source, matcher_version, observed_at) select library_id, 'grown-' || number,"
            " 'release', md5('group' || number)::uuid, md5('release' || number)::uuid, 'automatic', 14, now()"
            f" from library.local_albums, {numbers} where album_key = 'rel-none'")
        for table in ("local_albums", "local_tracks", "local_track_files", "local_album_musicbrainz_releases"):
            run(f"alter table library.{table} enable trigger user")
    with isolatedPostgres._connect(library.url) as connection:
        for table in READ_TABLES:
            connection.execute(f"analyze library.{table}")


def _rows_read(library, work):
    """The table rows `work(connection)` reads, inside its functions too."""
    count = ("select coalesce(sum(coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0)), 0)::bigint as n"
             " from pg_stat_xact_user_tables where relname = any(%s)")
    with isolatedPostgres._connect(library.url) as connection, connection.transaction(force_rollback=True):
        # A row the index alone answers is not counted, and vacuum decides when that is: here every row counts.
        connection.execute("set local enable_indexonlyscan = off")
        work(connection)
        return connection.execute(count, (list(READ_TABLES),)).fetchone()["n"]


def test_the_editions_of_ten_albums_are_counted_by_key_at_any_library_size(library):
    """Joined to all albums, one album's answer took two seconds in a library of 15,000 and a refresh a minute."""
    _pair(library)
    ids = {row["album_key"]: row["id"] for row in library.run("select id, album_key from library.local_albums")}
    read = {}
    for grown in (3_000, 9_000):  # 3,000, then 12,000 albums.
        _grow(library, grown)
        ten = [ids["rel-harbor"], ids["rel-else"], *(row["id"] for row in library.run(
            "select id from library.local_albums where album_key like 'grown-%%' order by id limit 8"))]
        read[grown] = {
            "one album": _rows_read(library, lambda connection: connection.execute(
                "select library.local_album_has_other_edition(%s)", (ids["rel-harbor"],)).fetchone()),
            "ten albums": _rows_read(library, lambda connection: connection.execute(
                _OTHER_EDITIONS_SQL, {"album_ids": ten}).fetchall()),
            "a title that joins no album": _rows_read(library, lambda connection: connection.execute(
                "update library.local_albums set title = title || ' (new)' where id = %s", (ten[-1],))),
        }
    print("ROWS", read)
    assert read[9_000]["one album"] <= 30 and read[9_000]["ten albums"] <= 200, read
    assert all(read[9_000][work] <= rows + 5 for work, rows in read[3_000].items()), read
    assert library.flagged() == ["rel-else", "rel-harbor"]


def _save(fixture, entries, **changed):
    fixture.adapter.persist_structural_tag_edit(
        changed_paths={entry["path"] for entry in entries},
        previous_file_entries={entry["path"]: dict(entry) for entry in entries},
        updated_file_entries={entry["path"]: {**entry, **changed} for entry in entries},
        changed_field_names=set(changed), rebuild_relation_projection=True)


@pytest.mark.parametrize(("changed", "called"), [
    ({"title": "New Song"}, False), ({"genre": "Folk"}, False), ({"title": "New Song", "genre": "Folk"}, False),
    ({"edition": "Deluxe Edition"}, True),
], ids=["title", "genre", "title and genre", "edition"])
def test_a_tag_save_calls_the_flags_triggers_only_where_it_changes_an_edition(
        watcher_repair_inventory, changed, called):  # noqa: F811
    fixture = watcher_repair_inventory
    entries = _two_track_album(fixture, "Quiet Harbour", "Quiet Harbour")
    fixture.seed(*entries)

    def run(sql):
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            return connection.execute(sql)

    # The albums' own trigger and the look every trigger asks for, the one of moved songs too.
    kept = [run(f"select pg_get_functiondef('library.{name}'::regprocedure) as body").fetchone()["body"]
            for name in ("capture_local_edition_changes()", "mark_local_album_editions(bigint)")]
    for body in kept:
        head = body[:body.index("AS $function$")].replace("LANGUAGE sql", "LANGUAGE plpgsql")
        run(head + "as $$ begin raise exception 'the flag was looked at'; end $$")
    try:
        if called:
            with pytest.raises(Exception, match="the flag was looked at"):
                _save(fixture, entries[:1], **changed)
        else:
            _save(fixture, entries[:1], **changed)
    finally:
        for body in kept:
            run(body)


@pytest.mark.parametrize(("back", "left"), [
    ({"edition": ""}, [("Quiet Harbour", "", False)]),
    ({"album": "Winter Quay"}, [("Quiet Harbour", "", False), ("Winter Quay", "Deluxe Edition", False)]),
], ids=["the edition is taken off", "the other edition gets another title"])
def test_an_edition_saved_on_one_song_updates_the_stored_flags(watcher_repair_inventory, back, left):  # noqa: F811
    """The song moves to an album of its own, another edition of the one it left: both are flagged. Its next move,
    back to the first album or on to one of another title, leaves neither flagged."""
    fixture = watcher_repair_inventory
    entries = _two_track_album(fixture, "Quiet Harbour", "Quiet Harbour")
    fixture.seed(*entries)
    repository = MusicBrainzCorrectionsPostgresRepository(dict(fixture.config), on_change=lambda *_args: None)

    def stored():
        repository.refresh(observed_at=NOW)
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            return [(row["title"], row["edition"], row["other_local_edition"]) for row in connection.execute(
                "select title, coalesce(metadata ->> 'edition', '') as edition, other_local_edition"
                # An edition's row whose songs went back to the album may be kept, empty: it is no album.
                " from library.local_albums where exists ("
                "   select 1 from library.local_tracks held where held.album_id = local_albums.id)"
                " order by 1, 2").fetchall()]

    assert stored() == [("Quiet Harbour", "", False)]
    _save(fixture, entries[:1], edition="Deluxe Edition")
    assert stored() == [("Quiet Harbour", "", True), ("Quiet Harbour", "Deluxe Edition", True)]
    _save(fixture, [{**entries[0], "edition": "Deluxe Edition"}], **back)
    assert stored() == left
