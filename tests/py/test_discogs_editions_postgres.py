"""Editions only Discogs knows (0777), on real isolated PostgreSQL: they join the albums of one Discogs master, are
placed by the idle step, and Album Details and the cards read the answer."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from music_app.services.library_browse_postgres import _album_musicbrainz_detail
from music_app.services.musicbrainz_album_discogs_lookup_postgres import (
    _EDITIONS_LEFT, _UNPLACED_EDITIONS, AlbumDiscogsLookupPostgresRepository)
from music_app.services.musicbrainz_correction_display import _PAYLOAD_SQL, project_correction_display
from music_app.services.musicbrainz_enrichment_postgres import _transaction
from tests.e2e.support import isolatedPostgres
from tests.py.test_discogs_edition_placement import _discogs, _processor, _tracks
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_musicbrainz_release_identity_postgres import NOW
from tests.py.test_other_local_edition_postgres import FIRST, HARBOR, _match, _tag, library  # noqa: F401 (fixture)
from tests.py.test_search_alias_maps_postgres import _nodes

MIGRATION = Path(__file__).resolve().parents[2] / \
    "migrations/postgres/0777_place_and_join_editions_known_only_from_discogs.sql"
SONGS = ("Song 1", "Song 2")


def _found(library, album_key, release, master=501, *, table="lookups", songs=SONGS):  # noqa: F811
    """The album's Discogs match, its two files paired with the release's first two songs."""
    library.run("insert into integration.discogs_releases (id, master_id, title, tracks, refreshed_at)"
                " values (%s, %s, 'Harbor Field', %s::jsonb, %s) on conflict do nothing",
                release, master, json.dumps(_tracks(songs)), NOW)
    pairing = json.dumps([{"disc_number": 1, "track_number": number, "release_disc": 1, "release_position": number,
                           "position": str(number)} for number in (1, 2)])
    columns, values = (", state, searched_signature", ", 'found', 'signature'") if table == "lookups" else ("", "")
    library.run(
        f"insert into library.local_album_discogs_{table} (library_id, album_key, discogs_release_id, match_quality,"
        f" track_pairing, observed_at{columns}) select library_id, album_key, %s,"
        f" 'order_exact', %s::jsonb, %s{values} from library.local_albums"
        " where album_key = %s on conflict (library_id, album_key) do update"
        " set discogs_release_id = excluded.discogs_release_id", release, pairing, NOW, album_key)


def _placements(library):  # noqa: F811
    return {row["album_key"]: (row["edition_checked"], row["edition_placement"], row["edition_own_tracks"])
            for table in ("lookups", "releases") for row in library.run(
                "select album_key, edition_checked, edition_placement, edition_own_tracks"
                f" from library.local_album_discogs_{table}")}


def _pages(library, album_key):  # noqa: F811
    with isolatedPostgres._connect(library.url) as connection:
        album = connection.execute("select id from library.local_albums where album_key = %s", (album_key,)).fetchone()
        return _album_musicbrainz_detail(connection, album["id"])["pages"]


def _place(library, discogs):  # noqa: F811
    repository = AlbumDiscogsLookupPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": library.url}, connect=isolatedPostgres._connect)
    return _processor(repository, discogs, [NOW]).process_next(worker_id="worker")


@pytest.mark.parametrize("table", ["lookups", "releases"])
def test_two_releases_of_one_master_are_editions_and_leave_each_other(library, table):  # noqa: F811
    _found(library, "rel-harbor", 600)
    _found(library, "rel-else", 601, table=table)
    assert library.flagged() == ["rel-else", "rel-harbor"]
    _found(library, "rel-else", 602, 502, table=table)
    assert library.flagged() == []
    _found(library, "rel-else", 601, table=table)
    assert library.flagged() == ["rel-else", "rel-harbor"]
    library.run(f"delete from library.local_album_discogs_{table} where album_key = 'rel-else'")
    assert library.flagged() == []


def test_two_copies_of_one_discogs_release_are_no_editions_whatever_their_tags(library):  # noqa: F811
    _tag(library, "rel-harbor", title="Amber Cedar", edition="Deluxe Edition")
    assert library.flagged() == ["rel-cedar", "rel-harbor"]
    _found(library, "rel-harbor", 600)
    _found(library, "rel-cedar", 600)
    assert library.flagged() == []


@pytest.mark.parametrize("table", ["lookups", "releases"])
def test_a_musicbrainz_release_decides_before_discogs(library, table):  # noqa: F811
    _found(library, "rel-harbor", 600)
    _found(library, "rel-else", 601, table=table)
    assert library.flagged() == ["rel-else", "rel-harbor"]
    _match(library, "rel-else", HARBOR, FIRST)
    assert library.flagged() == []
    library.run("update library.local_album_musicbrainz_releases set state = 'unresolved', release_mbid = null,"
                " release_group_mbid = null, diagnostic = 'no_title_match'")
    assert library.flagged() == ["rel-else", "rel-harbor"]
    _match(library, "rel-else", HARBOR, FIRST)
    assert library.flagged() == []


def test_the_artist_fallbacks_match_decides_before_a_lookups(library):  # noqa: F811
    _found(library, "rel-harbor", 600)
    _found(library, "rel-else", 601)
    assert library.flagged() == ["rel-else", "rel-harbor"]
    _found(library, "rel-else", 602, 502, table="releases")
    assert library.flagged() == []


def test_an_album_that_leaves_marks_one_only_discogs_knows(library):  # noqa: F811
    """The first album of the master has a MusicBrainz release: its refresh would not reach the last one."""
    first, second, third = (row["album_key"] for row in library.run(
        "select album_key from library.local_albums order by id limit 3"))
    for release, key in enumerate((first, second, third), start=600):
        _found(library, key, release)
    _match(library, first, HARBOR, FIRST)
    assert library.flagged() == sorted((second, third))
    library.run("delete from library.local_album_discogs_lookups where album_key = %s", second)
    assert library.flagged() == []


def test_the_migration_marks_one_album_of_each_master_and_the_matches_that_show_an_edition(library):  # noqa: F811
    _found(library, "rel-harbor", 600)
    _found(library, "rel-else", 601)
    _found(library, "rel-none", 602, 502)
    _tag(library, "rel-none", edition="Deluxe Edition")
    library.run("truncate library.musicbrainz_correction_refresh_marks")
    library.run("delete from library.musicbrainz_correction_refresh_runs")
    with isolatedPostgres._connect(library.url) as connection:
        connection.execute(MIGRATION.read_text(encoding="utf-8"))
    assert [row["total_albums"] for row in library.run(
        "select total_albums from library.musicbrainz_correction_refresh_runs where reason = 'local-editions'")] == [1]
    assert [row["album_key"] for row in library.run(
        "select album_key from library.local_album_discogs_lookups where edition_read_due")] == ["rel-none"]
    assert library.flagged() == ["rel-else", "rel-harbor"]


def _shows(library, edition, *keys):  # noqa: F811
    for key in keys:
        _tag(library, key, edition=edition)
    library.repository.refresh(observed_at=NOW)


def test_the_idle_step_places_the_matches_of_albums_that_show_an_edition_and_album_details_reads_it(library):  # noqa: F811
    _found(library, "rel-harbor", 600)
    _found(library, "rel-else", 601, table="releases")
    _match(library, "rel-cedar", HARBOR, FIRST)
    _found(library, "rel-cedar", 603, 503)
    discogs = _discogs(("Song 1",))
    library.repository.refresh(observed_at=NOW)
    assert not _place(library, discogs)["processed"] and discogs.calls == [], "no album shows an edition"
    _shows(library, "Deluxe Edition", "rel-harbor", "rel-else", "rel-cedar")
    assert _place(library, discogs) == {"processed": True, "state": "succeeded", "placed": 2, "left": 0}
    after = (True, "after", [[1, 2]])
    # The album MusicBrainz has a release of is not Discogs' to place, and its master is never asked for.
    assert _placements(library) == {"rel-harbor": after, "rel-else": after, "rel-cedar": (False, None, [])}
    assert discogs.calls == ["/masters/501", "/releases/700"]
    assert library.run("select id, main_release_id from integration.discogs_masters") == [
        {"id": 501, "main_release_id": 700}]
    pages = _pages(library, "rel-harbor")
    assert (pages["edition_own_tracks"], pages["discogs_release_id"], pages["state"]) == ([[1, 2]], 600, None)
    assert _pages(library, "rel-cedar")["edition_own_tracks"] is None
    payload = {"albums": [{"key": "rel-harbor", "name": "Harbor Field", "album_artist": "Amberline",
                           "edition": "Deluxe Edition"}]}
    project_correction_display({"ALBUM_HAVEN_APP_DATABASE_URL": library.url}, payload, connect=isolatedPostgres._connect)
    assert payload["albums"][0]["edition_on_tracks"] is True
    assert not _place(library, discogs)["processed"] and len(discogs.calls) == 2

    # Without its MusicBrainz release the album is Discogs' to place after all.
    library.run("delete from library.local_album_musicbrainz_releases where album_key = 'rel-cedar'")
    library.repository.refresh(observed_at=NOW)
    assert _place(library, _discogs(SONGS))["placed"] == 1
    assert _placements(library)["rel-cedar"] == (True, "none", [])


def test_a_match_written_anew_is_placed_again(library):  # noqa: F811
    _found(library, "rel-harbor", 600)
    _shows(library, "Deluxe Edition", "rel-harbor")
    _place(library, _discogs(("Song 1",)))
    write = "update library.local_album_discogs_lookups set track_pairing = "
    library.run(write + "track_pairing, observed_at = now()")
    assert _placements(library) == {"rel-harbor": (True, "after", [[1, 2]])}
    library.run(write + "track_pairing - 1")
    assert _placements(library) == {"rel-harbor": (False, None, [])}
    assert _place(library, _discogs(SONGS))["placed"] == 1


def test_a_match_written_again_meanwhile_stays_to_be_placed(library):  # noqa: F811
    _found(library, "rel-harbor", 600)
    _shows(library, "Deluxe Edition", "rel-harbor")
    repository = AlbumDiscogsLookupPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": library.url}, connect=isolatedPostgres._connect)
    [match] = repository.unplaced_editions(limit=5)["matches"]
    library.run("update library.local_album_discogs_lookups set track_pairing = track_pairing - 1")
    assert repository.store_edition_placements([{**match, "placement": "after", "own_tracks": [(1, 2)]}],
                                               masters={}, observed_at=NOW) == 1
    assert _placements(library) == {"rel-harbor": (False, None, [])}


@pytest.mark.parametrize(("sql", "parameters"), [
    (_UNPLACED_EDITIONS, {"limit": 10}),
    (_EDITIONS_LEFT, {}),
    (_PAYLOAD_SQL, {"album_keys": ["rel-harbor"]}),
    ("select id from integration.discogs_releases where master_id = 501", {}),
], ids=["batch", "left", "cards", "master"])
def test_the_matches_are_read_by_key(library, sql, parameters):  # noqa: F811
    with isolatedPostgres._connect(library.url) as connection, _transaction(connection):
        connection.execute("set local enable_seqscan = off")  # Shows a missing index whatever the table's size.
        [plan] = connection.execute("explain (format json) " + sql, parameters).fetchone()["QUERY PLAN"]
    scanned = {name for kind, name, *_counts in _nodes(plan) if kind == "Seq Scan"}
    assert not {name for name in scanned if "discogs" in name}
