"""A guest a track's credit line names has a gallery (credited_guests), on real isolated PostgreSQL: one only a
MusicBrainz correction or a song's title names, one a tag names who owns no album, and a library artist the release spells another way.
Nothing is stored for a guest, and an artist no correction and no title names reads no track."""
from __future__ import annotations

import json
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from music_app.services import library_browse_postgres as browse
from music_app.services.credited_guests import CREDITED_GUEST_TRACKS_SQL, credited_guest_albums
from music_app.services.track_rows import build_track_row_payload
from tests.e2e.support import isolatedPostgres
from tests.py.test_gallery_page_artist_facts_postgres import _library
from tests.py.test_musicbrainz_release_identity_postgres import AMBER, NOW

GROUP, RELEASE = str(uuid4()), str(uuid4())
VIEW = browse._root_sidebar_view_state({})
LOADERS = ("_load_selected_artist_rows", "_load_selected_artist_preview_rows")


def _part(name, join="", mbid=None):
    return {"name": name, "artist_name": name, "join_phrase": join, "artist_mbid": mbid or str(uuid4())}


@pytest.fixture
def library(monkeypatch):
    setup_url, albums = _library(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        # Artists are found by the key of their name, as a scan stores them.
        connection.execute("update library.local_artists set artist_key = lower(name)")
        connection.commit()
        yield connection, albums


def _correct(connection, album_key, *credits):
    """The album matched to a release that credits its songs so, each song's artist corrected to its credit."""
    connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                       " values (%s, 'Guests', %s)", (GROUP, NOW))
    connection.execute(
        "insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, media, refreshed_at)"
        " values (%s, %s, 'Guests', %s, %s)", (RELEASE, GROUP, Jsonb([{"position": 1, "tracks": [
            {"position": number, "artist_credit": credit} for number, credit in enumerate(credits, start=1)]}]), NOW))
    connection.execute(
        "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
        " release_mbid, matcher_version, observed_at) select library_id, album_key, 'release', %s, %s, 14, %s"
        " from library.local_albums where album_key = %s", (GROUP, RELEASE, NOW, album_key))
    for number, credit in enumerate(credits, start=1):
        shown = "".join(part["name"] + part["join_phrase"] for part in credit)
        assert connection.execute("update library.local_tracks set corrected_artist = %s where track_key = %s",
                                  (shown, f"{album_key}-{number}")).rowcount == 1


def _gallery(connection, artist):
    """What a gallery opened by the artist's name shows: the same albums, heads and roles from both of its loads."""
    repository = browse.PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"})
    full, preview = ({(row["artist_name"], row["album_id"], row["featured_kind"]) for row in getattr(repository, loader)(
        [artist], VIEW, credited_guests=True, connection=connection)} for loader in LOADERS)
    assert full == preview
    return full


def _stored(connection):
    return [connection.execute(f"select count(*) as n from library.{table}").fetchone()["n"]
            for table in ("local_artists", "local_album_featured_artists")]


def _links(connection, album_id, *names):
    return (browse._album_musicbrainz_detail(connection, album_id, credit_keys=[name.casefold() for name in names])
            .get("credit_galleries") or {})


def test_live_a_guest_only_a_correction_names_has_a_gallery_until_the_correction_is_undone(library):
    connection, albums = library
    before = _stored(connection)
    _correct(connection, "rel-cedar", [_part("Amberline", " feat. "), _part("Mira Halden", " & "), _part("Oren Vale")],
             [_part("Amberline", " feat. "), _part("Mira Halden")])

    # Two songs, one album; each of two guests joined by "&" is a name of its own, found in any case.
    assert _gallery(connection, "mira halden") == {("Mira Halden", albums["cedar"], "featured_track_artist")}
    assert _gallery(connection, "Oren Vale") == {("Oren Vale", albums["cedar"], "featured_track_artist")}
    assert _gallery(connection, "Mira Halden & Oren Vale") == set(), "the joined text is nobody"
    assert _gallery(connection, "Halden") == set(), "nor is a part of a name"
    assert _stored(connection) == before, "no artist and no credit is stored: the tree gains no name"

    # Undo clears the shown value; one song still credits the first guest.
    connection.execute("update library.local_tracks set corrected_artist = null where track_key = 'rel-cedar-1'")
    assert _gallery(connection, "Oren Vale") == set()
    assert len(_gallery(connection, "Mira Halden")) == 1
    connection.execute("update library.local_tracks set corrected_artist = null")
    assert _gallery(connection, "Mira Halden") == set()
    assert _stored(connection) == before


def test_live_the_payload_of_a_guests_gallery_names_the_guest_and_counts_the_albums_shown(library):
    connection, albums = library
    _correct(connection, "rel-cedar", [_part("Amberline", " feat. "), _part("Mira Halden")])
    repository = browse.PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"})
    for tier in ({}, {"payload_tier": "gallery_summary"}):
        payload = repository.build_selected_artist_payload(
            query_params={"artist": "Mira Halden", "surface": "albums", **tier}, _connection=connection)
        assert payload["selected_artist"] == "Mira Halden"
        (group,) = payload["primary_artist_groups"]
        assert group["artist"] == "Mira Halden"
        assert [album["name"] for album in group["albums"]] == ["Amber Cedar"]


def test_live_a_band_whose_name_holds_the_guests_is_not_the_guest(library):
    connection, albums = library
    _correct(connection, "rel-cedar", [_part("Amberline", " feat. "), _part("Halden & Vale")])
    assert _gallery(connection, "Vale") == set() == _gallery(connection, "Halden")
    assert _gallery(connection, "Halden & Vale") == {("Halden & Vale", albums["cedar"], "featured_track_artist")}


def test_live_a_library_artist_the_release_spells_another_way_is_that_artist(library):
    connection, albums = library
    connection.execute(
        "insert into integration.musicbrainz_artist_aliases (artist_mbid, alias_name, alias_normalized, provenance,"
        " observed_at) values (%s, 'The Amber Line', 'the amber line', 'test', %s)", (AMBER, NOW))
    _correct(connection, "rel-plain", [_part("Fictional plain", " feat. "), _part("The Amber Line", "", AMBER)])

    galleries = _links(connection, albums["plain"])
    assert galleries[AMBER] == "Amberline", "the link opens the artist the library has"
    shown = _gallery(connection, "Amberline")
    assert ("Amberline", albums["plain"], "featured_track_artist") in shown
    assert ("Amberline", albums["cedar"], "owner") in shown, "beside the artist's own albums"
    assert {name for name, _album, _kind in shown} == {"Amberline"}

    # The same spelling credited to another MusicBrainz artist is another artist.
    connection.execute("update integration.musicbrainz_releases set media = replace(media::text, %s, %s)::jsonb",
                       (AMBER, str(uuid4())))
    assert albums["plain"] not in {album for _name, album, _kind in _gallery(connection, "Amberline")}


def test_live_a_tag_guest_who_owns_no_album_has_a_link_and_a_gallery(library):
    connection, albums = library
    library_id = connection.execute("select library_id from library.local_albums limit 1").fetchone()["library_id"]
    guest = connection.execute("insert into library.local_artists (library_id, artist_key, name)"
                               " values (%s, 'sela marsh', 'Sela Marsh') returning id", (library_id,)).fetchone()["id"]
    assert _links(connection, albums["plain"], "Sela Marsh") == {}, "an artist credited nowhere has no gallery"
    connection.execute(
        "insert into library.local_album_featured_artists (library_id, album_id, artist_id, featured_kind)"
        " values (%s, %s, %s, 'featured_track_artist')", (library_id, albums["plain"], guest))
    assert _links(connection, albums["plain"], "Sela Marsh") == {"sela marsh": "Sela Marsh"}
    assert _gallery(connection, "Sela Marsh") == {("Sela Marsh", albums["plain"], "featured_track_artist")}


@pytest.mark.parametrize(("title", "tag_artist", "guest"), [
    ("Song (feat. Sela Marsh)", "Fictional plain", "Sela Marsh"),
    ("Song [Featuring Sela Marsh]", "Other Singer", "Sela Marsh"),
    ("Song featuring Sela Marsh", "Fictional plain", "Sela Marsh"),
    ("Defeat Sela Marsh", "Fictional plain", None),
    ("Song (feat. Sela Marshall)", "Fictional plain", None),
])
def test_live_a_guest_only_a_songs_title_names_has_a_gallery_where_the_line_shows_it(
        library, title, tag_artist, guest):
    connection, albums = library
    before = _stored(connection)
    connection.execute("update library.local_tracks set title = %s where track_key = 'rel-plain-1'", (title,))
    connection.execute(
        "update library.local_track_files files set metadata = jsonb_set(files.metadata,"
        " '{scan_cache,file_entry}', jsonb_build_object('artist', %s::text)) from library.local_tracks tracks"
        " where tracks.id = files.track_id and tracks.track_key = 'rel-plain-1'", (tag_artist,))
    line = build_track_row_payload({"path": "1", "title": title, "artist": tag_artist},
                                   album={"album_artist": "Fictional plain"})["secondary_credit"] or []
    assert ("Sela Marsh" in {part["name"] for part in line}) is bool(guest), "the line under the song"
    assert _gallery(connection, "sela marsh") == (
        {(guest, albums["plain"], "featured_track_artist")} if guest else set())
    assert _stored(connection) == before


def _tracks_read(connection, artist):
    params = {"names": [artist], "artist_keys": [artist.casefold()]}
    plan = next(iter(connection.execute("explain (analyze, format json) " + CREDITED_GUEST_TRACKS_SQL, params)
                     .fetchone().values()))

    def read(node):
        own = (node.get("Actual Rows", 0) + node.get("Rows Removed by Filter", 0)
               + node.get("Rows Removed by Index Recheck", 0)) * node.get("Actual Loops", 1)
        return (own if node.get("Relation Name") == "local_tracks" else 0) + sum(map(read, node.get("Plans", ())))

    return read((json.loads(plan) if isinstance(plan, str) else plan)[0]["Plan"])


# From the sizes a library has: PostgreSQL rightly reads a table of a few pages whole.
@pytest.mark.parametrize("songs", [8000, 32000])
def test_live_opening_an_artist_reads_the_tracks_that_name_it_and_no_others(library, songs):
    connection, _albums = library
    _correct(connection, "rel-cedar", [_part("Amberline", " feat. "), _part("Mira Halden")])
    connection.execute(
        "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number, track_number,"
        " duration_seconds, corrected_artist) select albums.library_id, albums.id, albums.artist_id, 'many-' || number,"
        " 'Tune (feat. Singer ' || number || ')', 1, number, 200, 'Fictional plain feat. Singer ' || number from library.local_albums albums,"
        " generate_series(1, %s) number where albums.album_key = 'rel-plain'", (songs,))
    connection.execute("update library.local_tracks set title = 'Coda (feat. Mira Halden)' where track_key = 'rel-plain-1'")
    connection.execute("analyze library.local_tracks")
    assert _tracks_read(connection, "Mira Halden") == 2, "one by its correction, one by its title"
    assert _tracks_read(connection, "Nobody Named So") == 0
    assert credited_guest_albums(connection, ["Nobody Named So"]) == {}
