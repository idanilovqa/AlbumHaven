"""Discogs-only albums in the Edits Queue on real isolated PostgreSQL: an album
MusicBrainz has no release for, matched to a Discogs release, proposes tag fixes from it on the same
path as a MusicBrainz release, labelled Discogs. MusicBrainz wins wherever it has a release.
"""
from __future__ import annotations

import json

from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_corrections_postgres import _corrections
from tests.py.test_musicbrainz_release_identity_postgres import NOW

DISCOGS = 4401


def _store_discogs(connection, release_id, title, artist, titles):
    connection.execute(
        "insert into integration.discogs_releases (id, title, tracks, artists, refreshed_at) values (%s, %s, %s, %s, %s)"
        " on conflict (id) do update set title = excluded.title, tracks = excluded.tracks,"
        " artists = excluded.artists, refreshed_at = excluded.refreshed_at",
        (release_id, title, json.dumps([{"position": str(index), "disc": 1, "title": song, "length": 200000,
                                         "artists": [], "section": None}
                                        for index, song in enumerate(titles, start=1)]),
         json.dumps([{"id": 77, "name": artist, "anv": None, "join": ""}]), NOW))


def _artist_fallback(connection, album_key, release_id):
    connection.execute(
        "insert into library.local_album_discogs_releases (library_id, album_key, discogs_release_id, observed_at)"
        " select library_id, album_key, %s, %s from library.local_albums where album_key = %s",
        (release_id, NOW, album_key))


def _lookup(connection, album_key, release_id):
    connection.execute(
        "insert into library.local_album_discogs_lookups (library_id, album_key, state, discogs_release_id,"
        " searched_signature, observed_at)"
        " select library_id, album_key, 'found', %s, 'sig', %s from library.local_albums where album_key = %s",
        (release_id, NOW, album_key))


def _stored(setup_url, album_key):
    with isolatedPostgres._connect(setup_url) as connection:
        return connection.execute(
            "select source, discogs_release_id, release_mbid::text from library.local_album_musicbrainz_corrections"
            " where album_key = %s", (album_key,)).fetchone()


def _changes(repository, album_key):
    return {(row["field"], row["proposed_value"], row["mode"], row["source"])
            for row in repository.album_rows(album_key=album_key)}


def test_an_album_only_discogs_knows_proposes_its_fixes_from_discogs(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _store_discogs(connection, DISCOGS, "Nothing At All", "Nobody Else", ["Song 1", "Song 2"])
        _artist_fallback(connection, "rel-none", DISCOGS)

    repository.refresh(observed_at=NOW)

    assert dict(_stored(setup_url, "rel-none")) == {"source": "discogs", "discogs_release_id": DISCOGS,
                                                     "release_mbid": None}
    # A Discogs release applies by the same correction rules as a MusicBrainz one: on a perfect match (every
    # track pairs, and every pair agrees on title and length) its artists apply at once, with Undo;
    # so does the title of a release that is certainly the album.
    assert _changes(repository, "rel-none") == {
        ("album", "Nothing At All", "auto", "discogs"), ("album_artist", "Nobody Else", "auto", "discogs"),
        ("artist", "Nobody Else", "auto", "discogs")}


def test_an_album_discogs_found_for_it_alone_is_compared_the_same_way(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _store_discogs(connection, DISCOGS, "Nothing At All", "Nobody", ["Song 1", "Song 2"])
        _lookup(connection, "rel-none", DISCOGS)

    repository.refresh(observed_at=NOW)

    assert _changes(repository, "rel-none") == {("album", "Nothing At All", "auto", "discogs")}


def test_musicbrainz_wins_where_both_have_a_release(monkeypatch):
    # Discogs is read only where MusicBrainz has no release: a release group alone has no tracklist, so an album
    # MusicBrainz decided only to one compares its found Discogs release (compare rules 10, 0437).
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _store_discogs(connection, DISCOGS, "A Discogs Title", "Someone Else", ["Other 1", "Other 2"])
        _artist_fallback(connection, "rel-cedar", DISCOGS)
        _lookup(connection, "rel-else", DISCOGS)  # a MusicBrainz release group only: no MusicBrainz release

    repository.refresh(observed_at=NOW)

    assert dict(_stored(setup_url, "rel-cedar"))["source"] == "musicbrainz"
    assert {source for *_change, source in _changes(repository, "rel-cedar")} == {"musicbrainz"}
    assert not {proposed for _field, proposed, *_rest in _changes(repository, "rel-cedar")} & {
        "A Discogs Title", "Someone Else", "Other 1", "Other 2"}
    assert dict(_stored(setup_url, "rel-else")) == {"source": "discogs", "discogs_release_id": DISCOGS,
                                                     "release_mbid": None}


def test_a_changed_discogs_release_is_compared_again(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _store_discogs(connection, DISCOGS, "Nothing At All", "Nobody", ["Song 1", "Song 2"])
        _artist_fallback(connection, "rel-none", DISCOGS)
    repository.refresh(observed_at=NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        _store_discogs(connection, DISCOGS, "Nothing Whatsoever", "Nobody", ["Song 1", "Song 2"])

    repository.refresh(observed_at=NOW)

    assert _changes(repository, "rel-none") == {("album", "Nothing Whatsoever", "auto", "discogs")}
    # Losing its Discogs release leaves the album with nothing to compare.
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.local_album_discogs_releases where album_key = 'rel-none'")
    repository.refresh(observed_at=NOW)
    assert _stored(setup_url, "rel-none") is None


def test_discogs_wins_where_mbid_info_found_the_musicbrainz_tracklist_malformed(monkeypatch):
    # A MusicBrainz release whose tracklist is malformed (a heading as track 1, every position
    # 1, no lengths) proposes nothing; where MBID Info matched a Discogs release, that release's fixes are proposed.
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _store_discogs(connection, DISCOGS, "A Discogs Title", "Amberline", ["Don't Wander", "Song 2"])
        _artist_fallback(connection, "rel-cedar", DISCOGS)
    repository.refresh(observed_at=NOW)
    assert dict(_stored(setup_url, "rel-cedar"))["source"] == "musicbrainz"

    # MBID Info marks the decision afterwards: the album is compared again, from Discogs.
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_album_musicbrainz_releases set signals = array_append(signals,"
                           " 'musicbrainz_tracklist_malformed') where album_key = 'rel-cedar'")
    repository.refresh(observed_at=NOW)

    assert dict(_stored(setup_url, "rel-cedar")) == {"source": "discogs", "discogs_release_id": DISCOGS,
                                                      "release_mbid": None}
    assert {(field, source) for field, _proposed, _mode, source in _changes(repository, "rel-cedar")} == {
        ("album", "discogs"), ("title", "discogs")}


def _richer(setup_url, album_key):
    from music_app.services.musicbrainz_corrections_postgres import _COMPARE_SQL

    with isolatedPostgres._connect(setup_url) as connection:
        album_id = connection.execute("select id from library.local_albums where album_key = %s",
                                      (album_key,)).fetchone()["id"]
        row = connection.execute(_COMPARE_SQL, {"album_ids": [album_id]}).fetchone()
    return row and (row["richer_discogs_tracks"], row["richer_discogs_pairing"])


def test_g8_a_musicbrainz_album_also_matched_on_discogs_reads_that_releases_titles_and_pairing(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    pairing = [{"disc_number": 1, "track_number": 2, "release_disc": 1, "release_position": 2}]
    with isolatedPostgres._connect(setup_url) as connection:
        _store_discogs(connection, DISCOGS, "Amber Cedar", "Amberline", ["Don't Wander", "Song 2 (Harbor Mix)"])
        _lookup(connection, "rel-cedar", DISCOGS)
        _store_discogs(connection, DISCOGS + 1, "Nothing At All", "Nobody", ["Song 1", "Song 2"])
        _artist_fallback(connection, "rel-none", DISCOGS + 1)
    repository.refresh(observed_at=NOW)
    tracks, stored_pairing = _richer(setup_url, "rel-cedar")
    assert [track["title"] for track in tracks] == ["Don't Wander", "Song 2 (Harbor Mix)"] and stored_pairing == []
    # A Discogs-only album compares Discogs itself: no second reading.
    assert _richer(setup_url, "rel-none") == (None, None)
    with isolatedPostgres._connect(setup_url) as connection:
        before = connection.execute("select count(*) as marks from library.musicbrainz_correction_refresh_marks"
                                    ).fetchone()["marks"]
        # The lookup's pairing changing marks the album (0455) and changes its signature.
        connection.execute("update library.local_album_discogs_lookups set track_pairing = %s::jsonb"
                           " where album_key = 'rel-cedar'", (json.dumps(pairing),))
        after = connection.execute("select count(*) as marks from library.musicbrainz_correction_refresh_marks"
                                   ).fetchone()["marks"]
        signature = connection.execute("select signature from library.local_album_musicbrainz_corrections"
                                       " where album_key = 'rel-cedar'").fetchone()["signature"]
    assert after == before + 1
    repository.refresh(observed_at=NOW)
    assert _richer(setup_url, "rel-cedar")[1] == pairing
    with isolatedPostgres._connect(setup_url) as connection:
        assert connection.execute("select signature from library.local_album_musicbrainz_corrections"
                                  " where album_key = 'rel-cedar'").fetchone()["signature"] != signature


def test_the_edition_that_leaves_a_title_is_proposed_beside_it_and_undone_with_it(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_albums set title = 'Harbour (Deluxe Edition)' where album_key = 'rel-none'")
        _store_discogs(connection, DISCOGS, "Harbour", "Nobody", ["Song 1", "Song 2"])
        _artist_fallback(connection, "rel-none", DISCOGS)
    repository.refresh(observed_at=NOW)

    def states():
        return {row["field"]: row["state"] for row in repository.album_rows(album_key="rel-none")}

    assert _changes(repository, "rel-none") == {
        ("album", "Harbour", "auto", "discogs"), ("edition", "Deluxe Edition", "auto", "discogs")}
    assert states() == {"album": "applied", "edition": "applied"}
    # Undo of the title brings the edition back with it.
    title = {"album_key": "rel-none", "field": "album", "disc_number": 0, "track_number": 0,
             "current_value": "Harbour (Deluxe Edition)", "proposed_value": "Harbour"}
    assert repository.decide(decision="undone", from_states=("applied",), rows=[title], actor_account_id=None,
                             observed_at=NOW) == 2
    assert states() == {"album": "undone", "edition": "undone"}
    # An edition written to the tags, and a fact of the Discogs release, each mark the album once.
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute("update library.local_albums set metadata = metadata || '{\"edition\": \"Deluxe Edition\"}'"
                           " where album_key = 'rel-none'")
        connection.execute("update integration.discogs_releases set country = 'UK' where id = %s", (DISCOGS,))
        assert connection.execute("select count(*) as marks from library.musicbrainz_correction_refresh_marks"
                                  ).fetchone()["marks"] == 2
    repository.refresh(observed_at=NOW)
    assert ("edition", "Deluxe Edition") not in {change[:2] for change in _changes(repository, "rel-none")}


def test_a_version_word_only_a_richer_discogs_release_names_applies_beside_musicbrainz(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    pairing = [{"disc_number": 1, "track_number": number, "release_disc": 1, "release_position": number}
               for number in (1, 2)]
    with isolatedPostgres._connect(setup_url) as connection:
        _store_discogs(connection, DISCOGS, "Amber Cedar", "Amberline", ["Don't Wander", "Song 2 (Live)"])
        _lookup(connection, "rel-cedar", DISCOGS)
        connection.execute("update library.local_album_discogs_lookups set track_pairing = %s::jsonb"
                           " where album_key = 'rel-cedar'", (json.dumps(pairing),))
        connection.execute("update integration.discogs_releases set released = '1999', country = 'UK',"
                           " formats = '[{\"name\": \"CD\"}]' where id = %s", (DISCOGS,))
    repository.refresh(observed_at=NOW)
    # The MusicBrainz release has no lengths: Discogs knows more of it.
    assert ("title", "Song 2 (Live)", "auto", "musicbrainz") in _changes(repository, "rel-cedar")


def test_a_match_marked_translated_proposes_its_titles_only_once_the_mark_goes(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    pairing = json.dumps([{"disc_number": 1, "track_number": place, "release_disc": 1, "release_position": place}
                          for place in (1, 2)])

    def marked(signals):
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute("update library.local_album_discogs_lookups set signals = %s::text[]", (signals,))
        repository.refresh(observed_at=NOW)
        return {(row["field"], row["proposed_value"]) for row in repository.album_rows(album_key="rel-none")}

    with isolatedPostgres._connect(setup_url) as connection:
        _store_discogs(connection, DISCOGS, "Nada", "Nobody Else", ["Overtura", "Marcha"])
        for place, song in enumerate(("Overture", "March"), start=1):
            connection.execute("update library.local_tracks set title = %s where track_number = %s and album_id ="
                               " (select id from library.local_albums where album_key = 'rel-none')", (song, place))
        _lookup(connection, "rel-none", DISCOGS)
        # Beside a MusicBrainz release, the same match's titles are the richer ones.
        _store_discogs(connection, DISCOGS + 1, "Amber Cedar", "Amberline", ["Don't Wander", "Song 2 (Harbor Mix)"])
        _lookup(connection, "rel-cedar", DISCOGS + 1)
        connection.execute("update library.local_album_discogs_lookups set track_pairing = %s::jsonb", (pairing,))

    titles = {("album", "Nada"), ("title", "Overtura"), ("title", "Marcha")}
    artists = {("album_artist", "Nobody Else"), ("artist", "Nobody Else")}
    assert marked(["durations", "translated_titles"]) == artists
    assert _richer(setup_url, "rel-cedar") == (None, None)
    # The release and its pairing are the same: the mark going, or coming, is what compares the album again.
    assert marked(["durations"]) == artists | titles
    assert _richer(setup_url, "rel-cedar")[1] == json.loads(pairing)
    assert marked(["durations", "translated_titles"]) == artists


def test_a_release_marked_translated_proposes_no_title_as_a_web_page_either(monkeypatch):
    """Album research keeps the album's Discogs release as a page too, proven by its lengths where the titles say nothing."""
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _store_discogs(connection, DISCOGS, "Nada", "Nobody Else", ["Overtura", "Marcha"])
        _lookup(connection, "rel-none", DISCOGS)
        pairs = [{"local_track_id": track["id"], "disc": 1, "number": track["track_number"], "artist": None} for track in connection.execute(
            "select tracks.id, tracks.track_number from library.local_tracks tracks join library.local_albums albums on albums.id = tracks.album_id"
            " where albums.album_key = 'rel-none' order by tracks.track_number").fetchall()]
        connection.execute(
            "insert into library.web_release_pages (library_id, album_key, url, site, title, artist, tracks, proves_album, observed_at,"
            " file_pairs, decided_by, file_count) select library_id, album_key, %s, 'discogs.com', 'Nada', 'Nobody Else', %s::jsonb, true, %s,"
            " %s::jsonb, 'm', %s from library.local_albums where album_key = 'rel-none'",
            (f"https://www.discogs.com/release/{DISCOGS}",
             json.dumps([{"disc": 1, "title": title, "length": 200000} for title in ("Overtura", "Marcha")]), NOW, json.dumps(pairs), len(pairs)))

    def compared(signals):
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute("update library.local_album_discogs_lookups set signals = %s::text[]", (signals,))
        repository.refresh(observed_at=NOW)
        return _stored(setup_url, "rel-none")["source"], {row["field"] for row in repository.album_rows(album_key="rel-none")}

    source, fields = compared(["durations", "translated_titles"])
    assert source == "discogs" and fields and not fields & {"album", "title"}
    assert compared(["durations"])[0] == "web"


def test_the_one_release_an_album_refuses_proposes_nothing_as_a_discogs_release_or_a_web_page(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _store_discogs(connection, DISCOGS, "Nothing At All", "Nobody Else", ["Song 1", "Song 2"])
        _lookup(connection, "rel-none", DISCOGS)
        refused, another = (row["mbid"] for row in connection.execute(
            "select mbid from integration.musicbrainz_releases order by mbid limit 2").fetchall())
        connection.execute(
            "insert into library.local_album_release_unlinks (library_id, album_key, unlinked_release_mbid, unlinked_at, only_this_release)"
            " select library_id, album_key, %s, %s, true from library.local_albums where album_key = 'rel-none'", (refused, NOW))
        connection.execute(
            "insert into integration.discogs_release_musicbrainz_releases (discogs_release_id, state, release_mbid, how, checked_at)"
            " values (%s, 'found', %s, 'url_relation', %s)", (DISCOGS, another, NOW))

    def compared(change=None):
        with isolatedPostgres._connect(setup_url) as connection:
            if change:
                connection.execute(*change)
            connection.execute("insert into library.musicbrainz_correction_refresh_marks (album_id)"
                               " select id from library.local_albums where album_key = 'rel-none'")
        repository.refresh(observed_at=NOW)
        return {source for *_change, source in _changes(repository, "rel-none")}

    assert compared() == {"discogs"}, "another release than the refused one"
    assert compared(("update integration.discogs_release_musicbrainz_releases set release_mbid = %s", (refused,))) == set()
    with isolatedPostgres._connect(setup_url) as connection:
        pairs = [{"local_track_id": track["id"], "disc": 1, "number": track["track_number"], "artist": None} for track in connection.execute(
            "select tracks.id, tracks.track_number from library.local_tracks tracks join library.local_albums albums on albums.id = tracks.album_id"
            " where albums.album_key = 'rel-none' order by tracks.track_number").fetchall()]
    page = json.dumps([{"disc": 1, "title": title, "length": 200000} for title in ("Song 1", "Song 2")])
    assert compared((
        "insert into library.web_release_pages (library_id, album_key, url, site, title, artist, tracks, proves_album, observed_at,"
        " file_pairs, decided_by, file_count) select library_id, album_key, %s, 'discogs.com', 'Nothing At All', 'Nobody Else', %s::jsonb, true, %s,"
        " %s::jsonb, 'm', %s from library.local_albums where album_key = 'rel-none'",
        (f"https://www.discogs.com/release/{DISCOGS}", page, NOW, json.dumps(pairs), len(pairs)))) == set()


def test_a_disc_of_a_discogs_release_takes_its_number_only_beside_another_of_its_discs(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)

    def compared(change):
        with isolatedPostgres._connect(setup_url) as connection:
            change(connection)
            connection.execute("insert into library.musicbrainz_correction_refresh_marks (album_id)"
                               " select id from library.local_albums where album_key = 'rel-none'")
        repository.refresh(observed_at=NOW)
        return [(row["track_number"], row["proposed_value"]) for row in repository.album_rows(album_key="rel-none")
                if row["field"] == "disc_number"]

    def disc(connection, album_key, position):
        connection.execute("update library.local_album_discogs_lookups set disc_position = %s where album_key = %s",
                           (position, album_key))

    def first_disc(connection):
        _store_discogs(connection, DISCOGS, "Nothing At All", "Nobody", ["Song 1"])
        connection.execute("update integration.discogs_releases set tracks = tracks || %s::jsonb where id = %s",
                           (json.dumps([{"position": "2-1", "disc": 2, "title": "Song 3", "length": 200000,
                                         "artists": [], "section": None}]), DISCOGS))
        connection.execute("update library.local_tracks set disc_number = null where album_id ="
                           " (select id from library.local_albums where album_key = 'rel-none')")
        _lookup(connection, "rel-none", DISCOGS)
        disc(connection, "rel-none", 1)

    def second_copy(connection):
        _lookup(connection, "rel-else", DISCOGS)
        disc(connection, "rel-else", 1)

    assert compared(first_disc) == []
    assert compared(second_copy) == [], "another copy of the same disc is no other disc"
    # Its other disc: every song takes the number, the album's own Song 2 too.
    assert compared(lambda connection: disc(connection, "rel-else", 2)) == [(1, "1"), (2, "1")]


def test_an_album_matched_to_a_later_disc_is_compared_with_it_and_again_once_its_pairing_changes(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)

    def paired(position):
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute(
                "update library.local_album_discogs_lookups set disc_position = %s, match_quality = 'order_exact',"
                " track_pairing = %s::jsonb where album_key = 'rel-none'",
                (position, json.dumps([{"disc_number": 1, "track_number": place, "release_disc": position,
                                        "release_position": place} for place in (1, 2)])))
        repository.refresh(observed_at=NOW)
        return {(row["track_number"], row["proposed_value"]) for row in repository.album_rows(album_key="rel-none")
                if row["field"] == "title"}

    with isolatedPostgres._connect(setup_url) as connection:
        _store_discogs(connection, DISCOGS, "Nothing At All", "Nobody", [])
        connection.execute("update integration.discogs_releases set tracks = %s::jsonb where id = %s", (json.dumps([
            {"position": f"{disc}-{place}", "disc": disc, "title": song, "length": 200000, "artists": [], "section": None}
            for disc, songs in ((1, ("Overtune", "Marsh")), (2, ("Overtura", "Marcha")))
            for place, song in enumerate(songs, start=1)]), DISCOGS))
        for place, song in enumerate(("Overture", "March"), start=1):
            connection.execute("update library.local_tracks set title = %s where track_number = %s and album_id ="
                               " (select id from library.local_albums where album_key = 'rel-none')", (song, place))
        _lookup(connection, "rel-none", DISCOGS)

    assert paired(1) == {(1, "Overtune"), (2, "Marsh")}
    assert paired(2) == {(1, "Overtura"), (2, "Marcha")}
