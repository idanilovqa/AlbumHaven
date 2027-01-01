"""Leftover song sets (migration 0288) on real isolated PostgreSQL: the store the matcher writes,
the Problematic Files label and the Album Details "LOCAL EXTRAS" section.

Each test owns its own library rows (a unique token), in the freshly prepared isolated database.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from music_app.services.album_local_extras import (
    EXTRA_LOCAL_TRACKS_LABEL,
    LOCAL_EXTRAS_SECTION,
    album_leftovers,
    write_album_leftovers,
)
from music_app.services.library_browse_postgres import _album_release_pages
from music_app.services.musicbrainz_enrichment_postgres import MusicBrainzEnrichmentPostgresRepository
from tests.e2e.support import isolatedPostgres
from tests.py.test_album_disc_split_displays_postgres import CountingConnection

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
RELEASE = "00000000-0000-4000-8000-0000000000e1"
OTHER_ALBUMS = 400  # production-calibration: many albums around the few each call is about


@pytest.fixture
def library():
    if not os.environ.get(isolatedPostgres.SETUP_DATABASE_ENV):
        pytest.skip("Dedicated isolated Postgres URLs not configured.")
    setup_url, runtime_url = isolatedPostgres.resolve_isolated_database_urls()
    isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
    token = "local-extras-" + uuid4().hex
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("""select libraries.id from app.bootstrap_owners owners
            join library.libraries libraries on libraries.owner_account_id=owners.account_id
            where owners.owner_key='local-bootstrap-owner' and libraries.name='Local Library'
              and libraries.library_kind='local'""").fetchone()["id"]
        root_id = connection.execute("""insert into library.library_roots
            (library_id,root_path,root_kind,is_active) values(%s,%s,'main_library',true) returning id""",
            (library_id, "/" + token)).fetchone()["id"]
        artist_id = connection.execute("""insert into library.local_artists (library_id,artist_key,name)
            values(%s,%s,%s) returning id""", (library_id, token, "Avlen")).fetchone()["id"]
        albums: dict[str, dict[str, object]] = {}

        def album(name: str, songs: int) -> None:
            row = connection.execute("""insert into library.local_albums (library_id,artist_id,album_key,title)
                values(%s,%s,%s,%s) returning id, album_key""",
                (library_id, artist_id, f"{token}-{name}", name)).fetchone()
            tracks = [connection.execute("""insert into library.local_tracks
                (library_id,album_id,artist_id,track_key,title,track_number)
                values(%s,%s,%s,%s,%s,%s) returning id""",
                (library_id, row["id"], artist_id, f"{token}-{name}-{n}", f"Song {n}", n)).fetchone()["id"]
                for n in range(1, songs + 1)]
            for n, track_id in enumerate(tracks, start=1):
                connection.execute("""insert into library.local_track_files (track_id,library_root_id,private_path)
                    values(%s,%s,%s)""", (track_id, root_id, f"/{token}/{name}/{n:02d}.flac"))
            albums[name] = {**dict(row), "tracks": tracks, "paths": [f"/{token}/{name}/{n:02d}.flac"
                                                                     for n in range(1, songs + 1)]}

        album("Harbour Lights", 5)
        album("Amber Cry", 3)
        for index in range(OTHER_ALBUMS):
            album(f"Other {index:03d}", 1)
    yield setup_url, library_id, albums


def _none(album, *indexes, folder="Harbour Lights/Live"):
    return {"folder": folder, "track_ids": [album["tracks"][i] for i in indexes], "outcome": "none",
            "release_mbid": None, "release_group_mbid": None, "disc_position": None, "signals": [],
            "diagnostic": "no_release_holds_the_set", "observed_at": NOW}


def test_leftover_sets_are_stored_per_album_and_a_repeat_or_an_empty_list_behaves(library):
    setup_url, library_id, albums = library
    harbour, amber = albums["Harbour Lights"], albums["Amber Cry"]
    own = {**_none(amber, 2, folder="Amber Cry/Single"), "outcome": "own_release", "release_mbid": RELEASE,
           "diagnostic": None, "signals": ["track_count", "track_list"]}
    with isolatedPostgres._connect(setup_url) as connection:
        counting = CountingConnection(connection)
        changed = write_album_leftovers(counting, library_id, {harbour["album_key"]: [_none(harbour, 3, 4)],
                                                               amber["album_key"]: [own]})
        assert changed == tuple(sorted([harbour["album_key"], amber["album_key"]]))
        assert counting.statements <= 2
        stored = album_leftovers(connection, library_id, [harbour["album_key"], amber["album_key"]])
        assert [(row["folder"], row["outcome"], row["track_ids"]) for row in stored[harbour["album_key"]]] == [
            ("Harbour Lights/Live", "none", harbour["tracks"][3:5])]
        assert stored[amber["album_key"]][0]["release_mbid"] == RELEASE

        # The same answer again writes nothing.
        counting = CountingConnection(connection)
        assert write_album_leftovers(counting, library_id, {harbour["album_key"]: [_none(harbour, 3, 4)]}) == ()
        assert counting.statements <= 2

        # An album whose songs all pair now sends an empty list: its rows go; others stay.
        assert write_album_leftovers(connection, library_id, {harbour["album_key"]: []}) == (harbour["album_key"],)
        assert album_leftovers(connection, library_id, [harbour["album_key"]]) == {}
        assert amber["album_key"] in album_leftovers(connection, library_id, [amber["album_key"]])


def test_one_folder_keeps_every_set_it_holds_and_only_the_one_that_ends_goes(library):
    setup_url, library_id, albums = library
    harbour = albums["Harbour Lights"]
    key, songs = harbour["album_key"], harbour["tracks"]
    other = {**_none(harbour, 1, 2), "outcome": "other_edition", "release_mbid": RELEASE, "diagnostic": None,
             "edition_tracks": [{"track_id": songs[n], "release_disc": 1, "release_position": n + 1,
                                 "title": f"Song {n + 1}"} for n in (1, 2)]}

    def stored(connection):
        return [(row["folder"], row["outcome"], row["track_ids"]) for row in album_leftovers(
            connection, library_id, [key]).get(key, [])]

    extras = ("Harbour Lights/Live", "none", songs[3:5])
    with isolatedPostgres._connect(setup_url) as connection:
        assert write_album_leftovers(connection, library_id, {key: [_none(harbour, 3, 4)]}) == (key,)
        assert write_album_leftovers(connection, library_id, {key: [_none(harbour, 3, 4), other]}) == (key,)
        assert stored(connection) == [extras, ("Harbour Lights/Live", "other_edition", songs[1:3])]
        counting = CountingConnection(connection)
        assert write_album_leftovers(counting, library_id, {key: [_none(harbour, 3, 4), other]}) == ()
        assert counting.statements <= 2
        assert write_album_leftovers(connection, library_id, {key: [_none(harbour, 3, 4)]}) == (key,)
        assert stored(connection) == [extras]


def test_the_write_costs_the_same_for_one_album_and_for_many(library):
    setup_url, library_id, albums = library
    others = [albums[f"Other {index:03d}"] for index in range(OTHER_ALBUMS)]
    with isolatedPostgres._connect(setup_url) as connection:
        small = CountingConnection(connection)
        write_album_leftovers(small, library_id, {others[0]["album_key"]: [_none(others[0], 0, folder="a")]})
        large = CountingConnection(connection)
        write_album_leftovers(large, library_id, {album["album_key"]: [_none(album, 0, folder="a")]
                                                  for album in others[1:]})
    assert small.statements == large.statements <= 2


def test_a_set_found_nowhere_labels_the_album_and_shows_last_under_local_extras(library):
    setup_url, library_id, albums = library
    harbour, amber = albums["Harbour Lights"], albums["Amber Cry"]
    own = {**_none(amber, 2), "outcome": "own_release", "release_mbid": RELEASE, "diagnostic": None}
    with isolatedPostgres._connect(setup_url) as connection:
        write_album_leftovers(connection, library_id, {harbour["album_key"]: [_none(harbour, 1, 2)],
                                                       amber["album_key"]: [own]})
        sections = _album_release_pages(connection, harbour["id"])[0]
        assert [(item["path"], item["section"], item["local_extra"]) for item in sections if item.get("path")] == [
            (harbour["paths"][1], LOCAL_EXTRAS_SECTION, True), (harbour["paths"][2], LOCAL_EXTRAS_SECTION, True)]
        # A set filed under another release is not an extra: it shows under that release's heading.
        assert [item.get("local_extra") for item in _album_release_pages(connection, amber["id"])[0]
                if item.get("path")] == [None]

    repository = MusicBrainzEnrichmentPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    rows = {row["album_key"]: row for row in repository.list_album_attention()}
    assert rows[harbour["album_key"]]["labels"] == [EXTRA_LOCAL_TRACKS_LABEL]
    assert amber["album_key"] not in rows
    assert [row["album_key"] for row in repository.list_album_attention(album_key=harbour["album_key"])] == [
        harbour["album_key"]]

    # Deleting the album removes its sets.
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.local_track_files where track_id = any(%s)", (harbour["tracks"],))
        connection.execute("delete from library.local_tracks where album_id = %s", (harbour["id"],))
        connection.execute("delete from library.local_albums where id = %s", (harbour["id"],))
        assert album_leftovers(connection, library_id, [harbour["album_key"]]) == {}


def test_a_set_on_another_edition_shows_as_that_disc_with_its_medium_title(library):
    setup_url, library_id, albums = library
    amber = albums["Amber Cry"]
    edition = str(uuid4())
    disc = {**_none(amber, 1, 2, folder="Amber Cry/Live"), "outcome": "edition_disc", "release_mbid": edition,
            "disc_position": 2, "diagnostic": None}
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("""insert into integration.musicbrainz_releases (mbid, title, media, refreshed_at)
            values (%s, 'Amber Cry (Deluxe)', %s, now())""", (edition, Jsonb([
            {"position": 1, "title": "", "track_count": 1}, {"position": 2, "title": "Live at the Harbour",
                                                              "track_count": 2}])))
        write_album_leftovers(connection, library_id, {amber["album_key"]: [disc]})
        sections = [item for item in _album_release_pages(connection, amber["id"])[0] if item.get("path")]
    assert sections == [{"path": path, "edition_disc": {"number": 2, "title": "Live at the Harbour"}}
                        for path in amber["paths"][1:3]]
    # A disc of another edition is not an extra.
    repository = MusicBrainzEnrichmentPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    assert amber["album_key"] not in {row["album_key"] for row in repository.list_album_attention()}


def test_a_set_of_another_release_shows_under_that_releases_title_and_type_and_is_no_extra(library):
    setup_url, library_id, albums = library
    amber = albums["Amber Cry"]
    group, single, unstored = str(uuid4()), str(uuid4()), str(uuid4())
    own = lambda folder, indexes, mbid: {**_none(amber, *indexes, folder=folder), "outcome": "own_release",
                                         "release_mbid": mbid, "diagnostic": None}
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("""insert into integration.musicbrainz_release_groups (mbid, title, primary_type, refreshed_at)
            values (%s, 'Breathe', 'Single', now())""", (group,))
        connection.execute("""insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, refreshed_at)
            values (%s, %s, 'Breathe', now())""", (single, group))
        write_album_leftovers(connection, library_id, {amber["album_key"]: [
            own("Amber Cry/Single", [1], single), own("Amber Cry/Other", [2], unstored)]})
        sections = {item["path"]: item for item in _album_release_pages(connection, amber["id"])[0] if item.get("path")}
    assert sections[amber["paths"][1]] == {"path": amber["paths"][1], "section": "Breathe • Single", "release_set": True}
    # A release not stored yet still gets a heading of its own.
    assert sections[amber["paths"][2]] == {"path": amber["paths"][2], "section": "Another release", "release_set": True}


def test_a_set_on_the_albums_discogs_release_shows_under_that_releases_title_and_is_no_extra(library):
    setup_url, library_id, albums = library
    amber = albums["Amber Cry"]
    discogs_id = uuid4().int % 2_000_000_000 + 1
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("""insert into integration.discogs_releases (id, title, refreshed_at)
            values (%s, 'Amber Cry (Deluxe)', now())""", (discogs_id,))
        write_album_leftovers(connection, library_id, {amber["album_key"]: [
            {**_none(amber, 1, folder="Amber Cry/Bonus"), "outcome": "other_release",
             "discogs_release_id": discogs_id}]})
        stored = album_leftovers(connection, library_id, [amber["album_key"]])[amber["album_key"]]
        sections = {item["path"]: item for item in _album_release_pages(connection, amber["id"])[0] if item.get("path")}
    assert [(row["outcome"], row["discogs_release_id"]) for row in stored] == [("other_release", discogs_id)]
    assert sections[amber["paths"][1]] == {"path": amber["paths"][1], "section": "EXTRA - Discogs (Amber Cry (Deluxe))",
                                           "release_set": True, "edition_discogs_release_id": discogs_id}
