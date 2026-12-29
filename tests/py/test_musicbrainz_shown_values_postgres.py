"""The second year on real Postgres: one keyed read gives cards and Album Details the
remix's own year beside the original year, for a release or a release group decision."""
from __future__ import annotations

from music_app.services.library_browse_postgres import _album_musicbrainz_release
from music_app.services.musicbrainz_correction_display import apply_correction_display, project_correction_display
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_corrections_postgres import _corrections


def _years(connection, album_key, original, edition):
    connection.execute("update library.local_album_musicbrainz_releases set original_year = %s, edition_year = %s,"
                       " edition_kind = 'remix' where album_key = %s", (original, edition, album_key))


def test_cards_and_album_details_show_the_second_year_beside_the_original_year(monkeypatch):
    setup_url, _repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _years(connection, "rel-cedar", 1993, 2001)  # a release decision; the tag year is the original
        _years(connection, "rel-else", 1993, 2004)   # a release group decision
        _years(connection, "rel-harbor", 1977, 2011)  # the shown tag year is not the original
        album_id = connection.execute(
            "select id from library.local_albums where album_key = 'rel-cedar'").fetchone()["id"]
        details = {"name": "Amber Cedar", "album_artist": "Amberline", "year": "1993", "tracks": [],
                   "musicbrainz_release": _album_musicbrainz_release(connection, album_id, [])}
        apply_correction_display(connection, details, album_id=album_id)

    payload = {"albums": [{"key": key, "name": "A", "album_artist": "Amberline", "year": 1993, "display_year": "1993"}
                          for key in ("rel-cedar", "rel-else", "rel-harbor", "rel-none")]}
    project_correction_display({"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, payload,
                               connect=lambda _url: isolatedPostgres._connect(setup_url))

    shown = {album["key"]: album.get("display_edition_year") for album in payload["albums"]}
    assert shown == {"rel-cedar": "2001", "rel-else": "2004", "rel-harbor": None, "rel-none": None}
    assert details["display_edition_year"] == "2001" and "display_year" not in details


def test_cards_and_album_details_link_each_credited_artist_to_its_library_gallery(monkeypatch):
    # A credit of several artists, each matched artist linked to its gallery.
    import json
    import uuid
    setup_url, _repository, _ids = _corrections(monkeypatch)
    ada, ben = str(uuid.uuid5(uuid.NAMESPACE_URL, "credit-ada")), str(uuid.uuid5(uuid.NAMESPACE_URL, "credit-ben"))
    with isolatedPostgres._connect(setup_url) as connection:
        album = connection.execute("select id, library_id, release_mbid from library.local_albums albums"
                                   " join library.local_album_musicbrainz_releases decision using (library_id, album_key)"
                                   " where album_key = 'rel-cedar'").fetchone()
        for mbid, name in ((ada, "Ada North"), (ben, "Ben Sol")):
            connection.execute("insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at)"
                               " values (%s, %s, now())", (mbid, name))
        connection.execute("update integration.musicbrainz_releases set artist_credit = %s where mbid = %s", (json.dumps([
            {"name": "Ada North", "artist_mbid": ada, "artist_name": "Ada North", "join_phrase": " & "},
            {"name": "Ben Sol", "artist_mbid": ben, "artist_name": "Ben Sol", "join_phrase": ""}]), album["release_mbid"]))
        local = connection.execute("insert into library.local_artists (library_id, artist_key, name) values (%s, 'ada north',"
                                   " 'Ada North') returning id", (album["library_id"],)).fetchone()["id"]
        connection.execute("insert into library.local_artist_musicbrainz_matches (library_id, local_artist_id, artist_mbid,"
                           " state, decision_source, evidence_summary) values (%s, %s, %s, 'matched', 'automatic', 'test')",
                           (album["library_id"], local, ada))
        details = {"name": "Amber Cedar", "album_artist": "Amberline", "year": "1993", "tracks": [],
                   "musicbrainz_release": _album_musicbrainz_release(connection, album["id"], [])}
        apply_correction_display(connection, details, album_id=album["id"])

    payload = {"albums": [{"key": "rel-cedar", "name": "A", "album_artist": "Amberline"}]}
    project_correction_display({"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, payload,
                               connect=lambda _url: isolatedPostgres._connect(setup_url))

    expected = [{"name": "Ada North", "join": " & ", "artist": "Ada North"}, {"name": "Ben Sol", "join": "", "artist": None}]
    assert payload["albums"][0]["display_artist"] == "Ada North & Ben Sol"
    assert payload["albums"][0]["artist_credit_links"] == expected
    assert details["artist_credit_links"] == expected


def test_cards_carry_the_artist_mbid_their_album_resolves_to(monkeypatch):
    # A card names the MusicBrainz artist its album resolves to (its own identity, else its artist's match), so a
    # gallery header joins only spellings of one MBID; an album with neither carries none.
    import uuid
    setup_url, _repository, _ids = _corrections(monkeypatch)
    matched, own = (str(uuid.uuid5(uuid.NAMESPACE_URL, name)) for name in ("card-matched", "card-own"))
    with isolatedPostgres._connect(setup_url) as connection:
        albums = {row["album_key"]: row for row in connection.execute(
            "select library_id, album_key, artist_id from library.local_albums"
            " where album_key in ('rel-cedar', 'rel-harbor')").fetchall()}
        for mbid, name in ((matched, "Amberline"), (own, "Amberline Elsewhere")):
            connection.execute("insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at)"
                               " values (%s, %s, now())", (mbid, name))
        cedar = albums["rel-cedar"]
        connection.execute("insert into library.local_artist_musicbrainz_matches (library_id, local_artist_id,"
                           " artist_mbid, state, decision_source, evidence_summary)"
                           " values (%s, %s, %s, 'matched', 'automatic', 'test')"
                           " on conflict (library_id, local_artist_id) do update set artist_mbid = excluded.artist_mbid,"
                           " state = 'matched'", (cedar["library_id"], cedar["artist_id"], matched))
        harbor = albums["rel-harbor"]
        connection.execute("insert into library.local_album_artist_identities (library_id, album_key, artist_mbid,"
                           " matcher_version) values (%s, %s, %s, 5)", (harbor["library_id"], harbor["album_key"], own))
        unmatched = connection.execute("insert into library.local_artists (library_id, artist_key, name)"
                                       " values (%s, 'card unmatched', 'Card Unmatched') returning id",
                                       (cedar["library_id"],)).fetchone()["id"]
        connection.execute("insert into library.local_albums (library_id, artist_id, album_key, title)"
                           " values (%s, %s, 'card-unmatched', 'Unmatched')", (cedar["library_id"], unmatched))

    payload = {"albums": [{"key": key, "name": "A", "album_artist": "Amberline"}
                          for key in ("rel-cedar", "rel-harbor", "card-unmatched")]}
    project_correction_display({"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, payload,
                               connect=lambda _url: isolatedPostgres._connect(setup_url))

    shown = {album["key"]: album.get("album_artist_mbid") for album in payload["albums"]}
    # rel-harbor's artist shares rel-cedar's match, but its own identity wins.
    assert shown == {"rel-cedar": matched, "rel-harbor": own, "card-unmatched": None}
    # A matched album's card says so, for its menu's wording; one without a match carries nothing.
    assert {album["key"]: album.get("has_musicbrainz_id") for album in payload["albums"]} == {
        "rel-cedar": True, "rel-harbor": True, "card-unmatched": None}
