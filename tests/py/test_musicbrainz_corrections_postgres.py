"""MusicBrainz data corrections and the Edits Queue on real isolated PostgreSQL (Delivery 2, S4).

Each test owns a freshly migrated isolated database. Nothing calls MusicBrainz: releases and
decisions are stored as a recorded release lookup would store them.
"""
from __future__ import annotations

import json
import re
from datetime import timedelta

import pytest

from music_app.services import musicbrainz_corrections_postgres as corrections_store
from music_app.services.musicbrainz_correction_display import apply_correction_display, project_correction_display
from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService
from music_app.services.musicbrainz_corrections_postgres import (
    MusicBrainzCorrectionsPostgresRepository,
    album_display_rows,
)
from tests.e2e.support import isolatedPostgres
from tests.py.edits_queue_runs_testing import decide_all
from tests.py.test_musicbrainz_release_identity_postgres import AMBER, GROUP, NOW, RELEASE, _seed

BOX = "00000000-0000-4000-8000-0000000000c2"


def _credit(*names):
    return [{"name": name, "artist_name": name, "join_phrase": " & " if index < len(names) - 1 else ""}
            for index, name in enumerate(names)]


def _medium(position, *tracks):
    return {"position": position, "tracks": [
        {"position": index, "title": title, "artist_credit": _credit(*artists)}
        for index, (title, *artists) in enumerate(tracks, start=1)]}


def _store_release(connection, mbid, title, credit, media):
    # The release's group first, where the test has not stored it.
    connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                       " values (%s, %s, %s) on conflict (mbid) do nothing", (GROUP, title, NOW))
    connection.execute(
        "insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit, media,"
        " refreshed_at) values (%s, %s, %s, %s, %s, %s)",
        (mbid, GROUP, title, json.dumps(credit), json.dumps(media), NOW))


def _store_group(connection):
    connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                       " values (%s, 'Amber Cedar', %s) on conflict do nothing", (GROUP, NOW))


def _decide(connection, album_key, *, state="release", release=RELEASE, disc_position=None, signals=(), tier=None):
    """A stored decision. ``tier`` ("cautious") is a release the matcher holds back on: not a certain match."""
    connection.execute(
        "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
        " release_mbid, disc_position, matcher_version, observed_at, match_quality, signals, certainty_tier,"
        " uncertain_evidence)"
        " select library_id, album_key, %s, %s, %s, %s, 4, %s, %s, %s, %s, %s from library.local_albums"
        " where album_key = %s",
        (state, GROUP, release if state == "release" else None, disc_position, NOW,
         "order_exact" if state == "release" else None, list(signals), tier, ["bonus_extras"] if tier else None,
         album_key))


# The rows one Edits Queue action decides, as album details reads them: approved rows read "applied", and those whose
# change is to the files "approved".
_PICKABLE = {("approve", "review"): {("review", "pending")},
             ("undo", "review"): {("review", "pending"), ("review", "applied"), ("review", "approved")},
             ("undo", "applied"): {("auto", "applied")},
             ("redo", "applied"): {("auto", "undone"), ("review", "undone")}}


def decide_album(service, action, album_key, section):
    """The Edits Queue's per-row action on every row of one album, picked as the page lists them."""
    picked = [{name: row[name] for name in ("field", "disc_number", "track_number", "current_value", "proposed_value")}
              | {"album_key": album_key}
              for row in service._repository.album_rows(album_key=album_key)
              if (row["mode"], row["state"]) in _PICKABLE[(action, section)]]
    return service.decide_rows(action=action, section=section, rows=picked, actor_account_id=None) if picked else 0


def _corrections(monkeypatch, *, harbor_tier="cautious"):
    """Three decided albums. The matcher holds back on rel-harbor's release (``harbor_tier``), so its album title
    waits for approval; None makes it a certain match, whose album fields apply."""
    setup_url, _repository, ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at) values (%s, 'Amber Cedar', %s)",
            (GROUP, NOW))
        # The first track differs by a typographic apostrophe (no difference) and by case (applied
        # automatically); the second track's artist credit waits: the release has no lengths, so the match is not
        # perfect.
        connection.execute("update library.local_tracks set title = 'don''t wander' where track_key = 'rel-cedar-1'")
        _store_release(connection, RELEASE, "Amber Cedar", _credit("Amberline"),
                       [_medium(1, ("Don’t Wander", "Amberline"), ("Song 2", "Amberline", "Guest Singer"))])
        _decide(connection, "rel-cedar")
        # One disc of a box set: local disc 1 is the release's second medium.
        _store_release(connection, BOX, "The Harbour Field", _credit("Amberline"),
                       [_medium(1, ("Wrong", "Amberline")), _medium(2, ("Song 1", "Amberline"), ("Song 2", "Amberline"))])
        _decide(connection, "rel-harbor", release=BOX, disc_position=2, tier=harbor_tier)
        # A release group alone proposes nothing.
        _decide(connection, "rel-else", state="release_group")
    repository = MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    return setup_url, repository, ids


OTHER_ARTIST = "00000000-0000-4000-8000-0000000000a7"


def _store_other_artists_release(connection, last_length_ms=200_000):
    """A release with the songs, lengths and title of the album 'rel-cedar', credited to an artist of another name."""
    connection.execute(
        "insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at) values (%s, 'Amber Cedar', %s)",
        (GROUP, NOW))
    songs = connection.execute(
        "select albums.title as album, tracks.title from library.local_tracks tracks join library.local_albums albums"
        " on albums.id = tracks.album_id where albums.album_key = 'rel-cedar' order by tracks.track_number").fetchall()
    connection.execute("update library.local_tracks set duration_seconds = 200 where album_id ="
                       " (select id from library.local_albums where album_key = 'rel-cedar')")
    credit = [{**part, "artist_mbid": OTHER_ARTIST} for part in _credit("Robin Example")]
    medium = _medium(1, *((song["title"], "Robin Example") for song in songs))
    for track in medium["tracks"]:
        track.update(length=200_000, artist_credit=credit)
    medium["tracks"][-1]["length"] = last_length_ms
    _store_release(connection, RELEASE, songs[0]["album"], credit, [medium])


def _match_artist(connection, found_by, alias=None):
    """The album 'rel-cedar' or its artist matched to the artist its release credits, who has one ``alias``."""
    connection.execute("insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at)"
                       " values (%s, 'Robin Example', %s)", (OTHER_ARTIST, NOW))
    if alias:
        connection.execute(
            "insert into integration.musicbrainz_artist_aliases (artist_mbid, alias_name, alias_normalized, provenance,"
            " observed_at) values (%s, %s, lower(%s), 'fixture', %s)", (OTHER_ARTIST, alias, alias, NOW))
    connection.execute("delete from library.local_artist_musicbrainz_matches where local_artist_id ="
                       " (select artist_id from library.local_albums where album_key = 'rel-cedar')")
    if found_by == "its album":
        connection.execute(
            "insert into library.local_album_artist_identities (library_id, album_key, artist_mbid, tag_differs,"
            " matcher_version) select library_id, album_key, %s, true, 1 from library.local_albums"
            " where album_key = 'rel-cedar'", (OTHER_ARTIST,))
        return
    connection.execute(
        "insert into library.local_artist_musicbrainz_matches (library_id, local_artist_id, artist_mbid, state,"
        " decision_source, evidence_summary, credit_name) select artists.library_id, artists.id, %s, 'matched', %s,"
        " 'fixture', case when %s then artists.name end from library.local_albums albums"
        " join library.local_artists artists on artists.id = albums.artist_id where albums.album_key = 'rel-cedar'",
        (OTHER_ARTIST, "manual" if found_by == "a person" else "automatic", found_by != "its name"))


@pytest.mark.parametrize(("found_by", "alias", "mode"), [
    ("the artist's albums", None, "review"), ("the artist's albums", "Casey Sample", "review"),
    ("its album", None, "review"),
    # The tag is "Amberline": an alias of the artist, whatever found it, with or without the tag's accents.
    ("the artist's albums", "Amberline", "auto"), ("its album", "\u00c4mberl\u012bne", "auto"),
    ("its name", None, "auto"), ("a person", None, "auto")])
def test_an_artist_found_by_its_albums_alone_does_not_make_another_name_its_own(monkeypatch, found_by, alias, mode):
    """The approval rule asks whom the tag names. An artist found because the album is on its release is no answer,
    unless the tag is one of its names; one found by its name, or chosen by a person, is."""
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _store_other_artists_release(connection)
        _match_artist(connection, found_by, alias)
        _decide(connection, "rel-cedar")
    repository = MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    repository.refresh(observed_at=NOW)

    assert {(row[0], row[2], row[4]) for row in _rows(repository, "rel-cedar") if row[0] in ("album_artist", "artist")} == {
        ("album_artist", "Robin Example", mode), ("artist", "Robin Example", mode)}
    library_writes_tags(setup_url, True)
    written = {row["field"] for row in repository.album_write(album_key="rel-cedar")["rows"]}
    assert ("album_artist" in written, "artist" in written) == ((mode == "auto"),) * 2


@pytest.mark.parametrize("found_by", ["the artist's albums", "its album"])
def test_an_alias_stored_after_the_comparison_takes_the_change_out_of_the_queue(monkeypatch, found_by):
    from music_app.services.musicbrainz_enrichment_postgres import MusicBrainzEnrichmentPostgresRepository

    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _store_other_artists_release(connection)
        _match_artist(connection, found_by)
        if found_by == "its album":  # The artist itself is one of the library's others, which its lookup refreshes.
            connection.execute(
                "update library.local_artist_musicbrainz_matches set artist_mbid = %s, state = 'matched'"
                " where local_artist_id = (select id from library.local_artists where name = 'Other')", (OTHER_ARTIST,))
        _decide(connection, "rel-cedar")
        looked_up = connection.execute(
            "select local_artist_id as id from library.local_artist_musicbrainz_matches where artist_mbid = %s",
            (OTHER_ARTIST,)).fetchone()["id"]
    settings = {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}
    corrections = MusicBrainzCorrectionsPostgresRepository(
        settings, connect=lambda _url: isolatedPostgres._connect(setup_url))

    def mode():
        corrections.refresh(observed_at=NOW)
        return next(row[4] for row in _rows(corrections, "rel-cedar") if row[0] == "album_artist")

    assert mode() == "review"
    artist = {"mbid": OTHER_ARTIST, "canonical_name": "Robin Example",
              "aliases": [{"name": "Amberline", "normalized_name": "amberline"}]}
    enrichment = MusicBrainzEnrichmentPostgresRepository(
        settings, connect=lambda _url: isolatedPostgres._connect(setup_url))
    assert enrichment.refresh_artist_projection(local_artist_id=looked_up, artist=artist, observed_at=NOW)
    assert mode() == "auto"


def _add_albums_of(connection, artist_key, count, *, changed):
    """``count`` albums of the artist, the first ``changed`` of them with a stored change of album artist."""
    params = {"artist": artist_key, "count": count, "changed": changed}
    connection.execute(
        "insert into library.local_albums (library_id, artist_id, album_key, title, metadata)"
        " select artists.library_id, artists.id, artists.artist_key || '::' || n, 'album ' || n, '{}'::jsonb"
        " from library.local_artists artists cross join generate_series(1, %(count)s::int) n"
        " where artists.artist_key = %(artist)s on conflict do nothing", params)
    connection.execute(
        "insert into library.local_album_musicbrainz_correction_rows (library_id, album_key, field, disc_number,"
        " track_number, current_value, proposed_value, kind, mode) select albums.library_id, albums.album_key,"
        " 'album_artist', 0, 0, 'Amberline', 'Robin Example', 'album_artist_renamed', 'review'"
        " from generate_series(1, %(changed)s::int) n join library.local_albums albums"
        " on albums.album_key = %(artist)s || '::' || n where not exists (select 1 from"
        " library.local_album_musicbrainz_correction_rows stored where stored.library_id = albums.library_id"
        " and stored.album_key = albums.album_key)", params)


def test_a_lookup_marks_only_albums_with_a_stored_change_of_album_artist_whatever_the_librarys_size(
        monkeypatch, record_property):
    """Each lookup of an artist stores its names, mostly the same ones: it reads its own albums, by key."""
    from music_app.services import musicbrainz_enrichment_postgres as enrichment_store
    from tests.py.bounded_interactions import scanned_table_rows

    setup_url, _repository, ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _match_artist(connection, "the artist's albums")
        _add_albums_of(connection, "rel-amber", 300, changed=3)
    enrichment = enrichment_store.MusicBrainzEnrichmentPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    marks = "library.musicbrainz_correction_refresh_marks"
    read = []
    for others in (1_000, 20_000):
        with isolatedPostgres._connect(setup_url) as connection:
            _add_albums_of(connection, "rel-unmatched", others, changed=others)
            connection.execute("analyze")
        for _lookup in range(2):  # The second stores the names the first did.
            with isolatedPostgres._connect(setup_url) as connection:
                connection.execute(f"delete from {marks}")
            assert enrichment.refresh_artist_projection(
                local_artist_id=ids["amber"], artist={"mbid": OTHER_ARTIST, "canonical_name": "Robin Example"},
                observed_at=NOW)
            with isolatedPostgres._connect(setup_url) as connection:
                marked = [row["album_key"] for row in connection.execute(
                    f"select album_key from {marks} mark join library.local_albums album on album.id = mark.album_id"
                    " order by album_key").fetchall()]
            assert marked == ["rel-amber::1", "rel-amber::2", "rel-amber::3"]
        with isolatedPostgres._connect(setup_url) as connection:
            plan = connection.execute(
                "explain (analyze, format json) " + enrichment_store._MARK_RENAMED_ALBUMS_SQL,
                {"local_artist_id": ids["amber"], "artist_mbid": OTHER_ARTIST}).fetchone()["QUERY PLAN"][0]
        read.append(scanned_table_rows(plan["Plan"]))
        record_property(f"mark_ms_beside_{others}_albums", plan["Execution Time"])
        record_property(f"mark_rows_beside_{others}_albums", read[-1])
    # The artist's 302 albums, its match and its changed albums' rows; the library's other albums are not read.
    assert max(read) <= 320, read


def test_the_artists_names_are_read_by_key(monkeypatch):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        album = connection.execute("select id from library.local_albums where album_key = 'rel-cedar'").fetchone()["id"]
        connection.execute("set enable_seqscan = off")
        for sql in (corrections_store._SIGNATURES_SQL, corrections_store._COMPARE_SQL):
            plan = str(connection.execute("explain (format json) " + sql, {"album_ids": [album]}).fetchone())
            assert "musicbrainz_artist_aliases" in plan
            for table in ("musicbrainz_artist_aliases", "musicbrainz_artists", "local_artist_musicbrainz_matches",
                          "local_album_artist_identities"):
                assert not re.search(r"'Node Type': 'Seq Scan'[^{}]*'Relation Name': '" + table + "'", plan), table


@pytest.mark.parametrize("last_length_ms", [200_000, 260_000])  # every length the same, or one differs
def test_another_artists_release_shows_its_album_artist_and_writes_it_only_once_approved(
        monkeypatch, last_length_ms):
    # MBID Info matches the album to another artist's release and flags the decision "artist_differs": the album
    # needs a data correction and its artist tags show the credited artist at once.
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _store_other_artists_release(connection, last_length_ms)
        _decide(connection, "rel-cedar", signals=("artist_differs",))
    repository = MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)

    assert repository.refresh(observed_at=NOW) == 1

    rows = _rows(repository, "rel-cedar")
    assert {(row[0], row[2], row[3], row[4], row[5]) for row in rows} == {
        # Another artist's name waits however certain the match is.
        ("album_artist", "Robin Example", "album_artist_renamed", "review", "pending"),
        ("artist", "Robin Example", "track_artist_renamed", "review", "pending")}
    assert [item["album_key"] for item in repository.list_summaries()["items"]] == ["rel-cedar"], "a change waits"

    def written():
        """The artist names Write to files writes, the album's and its songs'."""
        return {(row["field"], row["proposed_value"]) for row in repository.album_write(album_key="rel-cedar")["rows"]
                if row["field"] in ("album_artist", "artist")}

    for writes_tags in (True, False):
        library_writes_tags(setup_url, writes_tags)
        assert written() == set(), "not written before approval, whatever the setting"
    with isolatedPostgres._connect(setup_url) as connection:
        shown = connection.execute("select corrected_album_artist from library.local_albums"
                                   " where album_key = 'rel-cedar'").fetchone()
    assert shown["corrected_album_artist"] == "Robin Example", "shown at once"
    assert decide_all(service, action="approve", section="review") == len(rows)
    assert {row[-1] for row in _rows(repository, "rel-cedar")} == {"applied"}
    for writes_tags in (True, False):
        library_writes_tags(setup_url, writes_tags)
        assert written() == {("album_artist", "Robin Example"), ("artist", "Robin Example")}, "approved, it is written on both settings"


def test_titles_on_each_others_songs_wait_and_are_approved_as_one_track_order_change(monkeypatch):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at) values (%s, 'Amber Cedar', %s)",
            (GROUP, NOW))
        # The album's files are "Song 1", "Song 2".
        _store_release(connection, RELEASE, "Amber Cedar", _credit("Amberline"),
                       [_medium(1, ("Song 2", "Amberline"), ("Song 1", "Amberline"))])
        _decide(connection, "rel-cedar")
    repository = MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    library_writes_tags(setup_url, True)
    repository.refresh(observed_at=NOW)

    def titles():
        return [(row["track_number"], row["proposed_value"], row["kind"], row["state"])
                for row in repository.album_rows(album_key="rel-cedar") if row["field"] == "title"]

    def shown():
        with isolatedPostgres._connect(setup_url) as connection:
            return [row["corrected_title"] for row in connection.execute(
                "select corrected_title from library.local_tracks where track_key like 'rel-cedar-%' order by track_key")]

    assert titles() == [(1, "Song 2", "track_order", "pending"), (2, "Song 1", "track_order", "pending")]
    assert shown() == [None, None], "each is the album's other song's title: not shown before approval, on a certain match too"
    assert repository.album_write(album_key="rel-cedar")["rows"] == [], "no title is written before approval"
    one = {"album_key": "rel-cedar", "field": "title", "disc_number": 1, "track_number": 1,
           "current_value": "Song 1", "proposed_value": "Song 2"}
    assert service.decide_rows(action="approve", section="review", rows=[one], actor_account_id=None) == 2
    assert shown() == ["Song 2", "Song 1"]
    assert {(row["track_number"], row["proposed_value"]) for row in repository.album_write(album_key="rel-cedar")["rows"]} == {
        (1, "Song 2"), (2, "Song 1")}


@pytest.mark.parametrize("signals,tier", [((), None), (("lengths_proven",), "cautious")])
def test_a_song_placed_by_its_length_alone_has_its_title_written_only_once_approved(monkeypatch, signals, tier):
    # The second file has the release song's length and place under another title: on a certain match too, its title
    # waits, whatever the setting. A certain match shows it meanwhile; another, where half of the album's titles would
    # change, is reviewed whole and shows none.
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at) values (%s, 'Amber Cedar', %s)",
            (GROUP, NOW))
        connection.execute("update library.local_tracks set duration_seconds = 200 where album_id ="
                           " (select id from library.local_albums where album_key = 'rel-cedar')")
        # The album's files are "Song 1", "Song 2".
        medium = _medium(1, ("Song 1", "Amberline"), ("Quiet Harbour", "Amberline"))
        for track in medium["tracks"]:
            track["length"] = 200_000
        _store_release(connection, RELEASE, "Amber Cedar", _credit("Amberline"), [medium])
        _decide(connection, "rel-cedar", signals=signals, tier=tier)
    repository = MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    repository.refresh(observed_at=NOW)

    def titles(rows):
        return [(row["track_number"], row["proposed_value"]) for row in rows if row["field"] == "title"]

    waiting = [row for row in repository.album_rows(album_key="rel-cedar") if row["field"] == "title"]
    assert [(row["track_number"], row["kind"], row["mode"], row["state"]) for row in waiting] == [
        (2, "track_title", "review", "pending")]
    for writes_tags in (True, False):
        library_writes_tags(setup_url, writes_tags)
        assert titles(repository.album_write(album_key="rel-cedar")["rows"]) == [], "not written before approval"
    with isolatedPostgres._connect(setup_url) as connection:
        shown = connection.execute("select corrected_title from library.local_tracks"
                                   " where track_key = 'rel-cedar-2'").fetchone()["corrected_title"]
    assert shown == (None if tier else "Quiet Harbour")
    decide_all(service, action="approve", section="review")
    assert titles(repository.album_write(album_key="rel-cedar")["rows"]) == [(2, "Quiet Harbour")]


def test_a_listen_is_named_as_the_app_shows_its_track_and_by_its_tags_once_the_change_is_undone(monkeypatch):
    # Rule: scrobbles and listen history carry the names the app shows. On a match that is not certain a waiting
    # "artist renamed" change is not shown; approved it is, written or not, and undone it goes back to the tags.
    from music_app.services.musicbrainz_correction_display import with_corrected_listen_names

    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at) values (%s, 'Amber Cedar', %s)",
            (GROUP, NOW))
        tracks = connection.execute(
            "select tracks.id, tracks.title, tracks.library_id, artists.name as artist, albums.title as album"
            " from library.local_tracks tracks join library.local_albums albums on albums.id = tracks.album_id"
            " join library.local_artists artists on artists.id = albums.artist_id"
            " where albums.album_key = 'rel-cedar' order by tracks.track_number").fetchall()
        _store_release(connection, RELEASE, tracks[0]["album"], _credit("Robin Example"),
                       [_medium(1, *((track["title"], "Robin Example") for track in tracks))])
        # A release the matcher holds back on: the album artist waits with the songs' artists.
        _decide(connection, "rel-cedar", signals=("artist_differs",), tier="cautious")
        root_id = connection.execute(
            "insert into library.library_roots (library_id, root_path, root_kind, is_active)"
            " values (%s, 'C:\\fixture\\Listen', 'main_library', true) returning id",
            (tracks[0]["library_id"],)).fetchone()["id"]
        path = "C:\\fixture\\Listen\\Amber Cedar\\01.mp3"
        connection.execute("insert into library.local_track_files (track_id, library_root_id, private_path, metadata)"
                           " values (%s, %s, %s, '{}'::jsonb)", (tracks[0]["id"], root_id, path))
    repository = MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    repository.refresh(observed_at=NOW)
    first, library_id = tracks[0], tracks[0]["library_id"]
    tagged = {"title": first["title"], "artist": first["artist"], "album": first["album"],
              "album_artist": first["artist"], "duration_seconds": 200}
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}
    connect = lambda _url: isolatedPostgres._connect(setup_url)

    def named(**track):
        return with_corrected_listen_names(config, {**tagged, **track}, library_id=library_id, connect=connect)

    def credited(name):
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute("update integration.musicbrainz_releases set artist_credit = %s::jsonb where mbid = %s", (
                json.dumps([{"name": name, "artist_name": "Robin Example", "join_phrase": ""}]), RELEASE))

    assert named(path=path) == {**tagged, "path": path}, "a waiting change is not shown on an uncertain match"
    credited("Robin Ex.")
    assert named(path=path) == {**tagged, "path": path}, "nor is the release's own credit while the change waits"
    credited("Robin Example")
    # The album artist and each of its two tracks' artists.
    assert decide_all(service, action="approve", section="review") == 3
    shown = {**tagged, "artist": "Robin Example", "album_artist": "Robin Example"}
    assert named(path=path) == {**shown, "path": path}
    assert named(canonical_match={"library_track_id": str(first["id"])}) == {
        **shown, "canonical_match": {"library_track_id": str(first["id"])}}
    assert named(path=path, title="Edited Elsewhere")["title"] == "Edited Elsewhere", "no title correction: as sent"
    assert with_corrected_listen_names(config, {**tagged, "path": path}, library_id=library_id + 1,
                                       connect=connect) == {**tagged, "path": path}, "another library's track"

    assert decide_album(service, "undo", "rel-cedar", "review") == 3

    assert named(path=path) == {**tagged, "path": path}, "an undone change sends the tag it was undone to"
    credited("Robin Ex.")
    assert named(path=path) == {**tagged, "path": path}, "undone, the release's own credit is not sent either"
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.local_album_musicbrainz_correction_rows"
                           " where album_key = 'rel-cedar' and field = 'album_artist'")
    assert named(path=path)["album_artist"] == "Robin Ex.", "with no change of the album artist its credit is"

    # A joint credit, its first artist under the main name: the album artist the card and the player show.
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update integration.musicbrainz_releases set artist_credit = %s::jsonb where mbid = %s",
                           (json.dumps(_credit("Robin Example", "Casey Example")), RELEASE))
    [card] = project_correction_display(config, {"albums": [
        {"key": "rel-cedar", "name": first["album"], "album_artist": first["artist"]}]}, connect=connect)["albums"]
    assert card["display_artist"] == "Robin Example & Casey Example"
    joint = named(path=path)
    assert (joint["album_artist"], joint["artist"]) == (card["display_artist"], card["display_artist"])
    # The web player names a track's own artist as its album artist too: a guest's track keeps the guest.
    guest = named(path=path, artist="Guest Singer", album_artist="Guest Singer")
    assert (guest["album_artist"], guest["artist"]) == (card["display_artist"], "Guest Singer")


def test_an_untagged_album_matched_by_file_names_fills_its_placeholder_artists_automatically(monkeypatch):
    # No artist tags: the album artist is empty and one track says "[unknown]". MBID Info matched the album by
    # its file names ("file_names", which is not "artist_differs"). The release's artist fills the placeholders
    # automatically, on this album alone, and Problematic Files lists nothing.
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at) values (%s, 'Amber Cedar', %s)",
            (GROUP, NOW))
        unknown = connection.execute(
            "insert into library.local_artists (library_id, artist_key, name, metadata)"
            " select library_id, 'rel-unknown', '[unknown]', '{}'::jsonb from library.local_albums"
            " where album_key = 'rel-cedar' returning id").fetchone()["id"]
        connection.execute("update library.local_albums set artist_id = null where album_key = 'rel-cedar'")
        connection.execute("update library.local_tracks set artist_id = case when track_key = 'rel-cedar-1' then %s end"
                           " where track_key like 'rel-cedar-%%'", (unknown,))
        titles = [row["title"] for row in connection.execute(
            "select tracks.title from library.local_tracks tracks join library.local_albums albums"
            " on albums.id = tracks.album_id where albums.album_key = 'rel-cedar' order by tracks.track_number")]
        album = connection.execute("select title from library.local_albums where album_key = 'rel-cedar'").fetchone()
        _store_release(connection, RELEASE, album["title"], _credit("Amberline"),
                       [_medium(1, *((title, "Amberline") for title in titles))])
        _decide(connection, "rel-cedar", signals=("file_names",))
    repository = MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))

    assert repository.refresh(observed_at=NOW) == 1

    rows = _rows(repository, "rel-cedar")
    assert {(row[0], row[2], row[3], row[4], row[5]) for row in rows} == {
        ("album_artist", "Amberline", "placeholder", "auto", "applied"),
        ("artist", "Amberline", "placeholder", "auto", "applied")}
    assert len([row for row in rows if row[0] == "artist"]) == len(titles), "every track artist, [unknown] or empty"
    assert repository.list_summaries() == {"items": [], "total": 0}, "automatic: not a data correction"
    with isolatedPostgres._connect(setup_url) as connection:
        shown = connection.execute("select corrected_album_artist from library.local_albums"
                                   " where album_key = 'rel-cedar'").fetchone()
    assert shown["corrected_album_artist"] == "Amberline"

    # 0391 marks the album with placeholder artists, not a compared album whose tags are all real.
    sql = (__import__("pathlib").Path(__file__).resolve().parents[2] / "migrations" / "postgres"
           / "0391_mark_musicbrainz_corrections_for_placeholder_tags.sql").read_text(encoding="utf-8")
    with isolatedPostgres._connect(setup_url) as connection:
        _decide(connection, "rel-harbor")
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute(sql)
        marked = {row["album_key"] for row in connection.execute(
            "select albums.album_key from library.musicbrainz_correction_refresh_marks marks"
            " join library.local_albums albums on albums.id = marks.album_id")}
    assert marked == {"rel-cedar"}


def test_an_untagged_track_beside_a_tagged_disc_is_disc_0_compared_with_the_next_medium_and_shown(monkeypatch):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at) values (%s, 'Amber Cedar', %s)",
            (GROUP, NOW))
        # Track 1 keeps its disc 1 tag; the other track has no disc tag and repeats track number 1.
        connection.execute("update library.local_tracks set disc_number = 1 where track_key = 'rel-cedar-1'")
        connection.execute("update library.local_tracks set disc_number = null, track_number = 1, title = 'score one'"
                           " where track_key = 'rel-cedar-2'")
        first = connection.execute("select title from library.local_tracks where track_key = 'rel-cedar-1'").fetchone()
        album = connection.execute("select title from library.local_albums where album_key = 'rel-cedar'").fetchone()
        _store_release(connection, RELEASE, album["title"], _credit("Amberline"),
                       [_medium(1, (first["title"], "Amberline")), _medium(2, ("Score One", "Amberline"))])
        _decide(connection, "rel-cedar")
    repository = MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))

    assert repository.refresh(observed_at=NOW) == 1

    assert [(row["field"], row["disc_number"], row["track_number"], row["proposed_value"], row["state"])
            for row in repository.album_rows(album_key="rel-cedar")] == [
                # The untagged track is on the release's second disc (disc numbers applied).
                ("disc_number", 0, 1, "2", "applied"), ("title", 0, 1, "Score One", "applied")]
    with isolatedPostgres._connect(setup_url) as connection:
        shown = {row["track_key"]: row["corrected_title"] for row in connection.execute(
            "select track_key, corrected_title from library.local_tracks where track_key like 'rel-cedar-%'")}
    assert shown == {"rel-cedar-1": None, "rel-cedar-2": "Score One"}

    # 0390 marks only compared albums with both tagged and untagged tracks, or with an undone change.
    sql = (__import__("pathlib").Path(__file__).resolve().parents[2] / "migrations" / "postgres"
           / "0390_mark_musicbrainz_corrections_for_untagged_discs.sql").read_text(encoding="utf-8")
    with isolatedPostgres._connect(setup_url) as connection:
        _decide(connection, "rel-harbor")
        connection.execute("update library.local_tracks set disc_number = null where track_key like 'rel-harbor-%'")
        _decide(connection, "rel-else")
        connection.execute(
            "insert into library.local_album_musicbrainz_correction_decisions (library_id, album_key, field,"
            " disc_number, track_number, current_value, proposed_value, decision, decided_at)"
            " select library_id, album_key, 'album', 0, 0, title, 'Elsewhere', 'skipped', now()"
            " from library.local_albums where album_key = 'rel-else'")
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute(sql)
        marked = {row["album_key"] for row in connection.execute(
            "select albums.album_key from library.musicbrainz_correction_refresh_marks marks"
            " join library.local_albums albums on albums.id = marks.album_id")}
    assert marked == {"rel-cedar", "rel-else"}


def test_an_undone_album_stays_in_problematic_files_until_its_tags_match_the_release(monkeypatch):
    # Only an automatic change differs, so the album is not listed; once the library owner undoes it, it is
    # listed as Data Correction Needed with its row Undone, and it leaves by itself once the tags match.
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at) values (%s, 'Amber Cedar', %s)",
            (GROUP, NOW))
        connection.execute("update library.local_tracks set title = 'don''t wander' where track_key = 'rel-cedar-1'")
        second = connection.execute("select title from library.local_tracks where track_key = 'rel-cedar-2'").fetchone()
        album = connection.execute("select title from library.local_albums where album_key = 'rel-cedar'").fetchone()
        _store_release(connection, RELEASE, album["title"], _credit("Amberline"),
                       [_medium(1, ("Don’t Wander", "Amberline"), (second["title"], "Amberline"))])
        _decide(connection, "rel-cedar")
    repository = MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)

    def listed():
        summaries = repository.list_summaries()
        return [item["album_key"] for item in summaries["items"]], summaries["total"]

    repository.refresh(observed_at=NOW)
    assert listed() == ([], 0), "an automatic change alone stays in the Edits Queue"

    assert decide_album(service, "undo", "rel-cedar", "applied") == 1
    assert listed() == (["rel-cedar"], 1)
    assert repository.list_summaries(album_keys=["rel-cedar"])["items"][0]["album_key"] == "rel-cedar"
    assert [row[-1] for row in _rows(repository, "rel-cedar")] == ["undone"]

    assert decide_album(service, "redo", "rel-cedar", "applied") == 1
    assert listed() == ([], 0), "redone: nothing is left to correct there"
    assert decide_album(service, "undo", "rel-cedar", "applied") == 1

    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_tracks set title = 'Don’t Wander' where track_key = 'rel-cedar-1'")
    repository.refresh(observed_at=NOW)
    assert listed() == ([], 0), "the tags match the release: nothing left to correct"


def test_redo_applies_an_automatic_change_and_approves_one_that_waited_also_after_they_left_the_queue(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    clock = {"now": NOW}
    service = MusicBrainzCorrectionService(repository, now=lambda: clock["now"])
    monkeypatch.setattr("music_app.services.musicbrainz_corrections_postgres._utc_now", lambda: clock["now"])
    repository.refresh(observed_at=NOW)

    def shown():
        with isolatedPostgres._connect(setup_url) as connection:
            return connection.execute("select corrected_title from library.local_tracks"
                                      " where track_key = 'rel-cedar-1'").fetchone()["corrected_title"]

    def states():
        return {(row["mode"], row["state"]) for row in repository.album_rows(album_key="rel-cedar")}

    waiting = sum(1 for row in repository.album_rows(album_key="rel-cedar") if row["mode"] == "review")
    applied = shown()
    assert applied == "Don’t Wander"
    assert decide_album(service, "undo", "rel-cedar", "applied") == 1
    assert decide_album(service, "undo", "rel-cedar", "review") == waiting > 0
    assert shown() is None and states() == {("auto", "undone"), ("review", "undone")}
    # Gone from the queue: cleared, and long past its days.
    clock["now"] = NOW + timedelta(minutes=5)
    service.clear_applied(actor_account_id=None)
    clock["now"] = NOW + timedelta(days=30)
    assert service.edits_queue(section="applied")["kinds"] == []

    assert decide_album(service, "redo", "rel-cedar", "applied") == waiting + 1

    assert shown() == applied and states() == {("auto", "applied"), ("review", "applied")}
    assert sum(group["rows"] for group in service.edits_queue(section="applied")["kinds"]) == 1, "listed again"
    assert sum(1 for row in repository.album_rows(album_key="rel-cedar") if row["mode"] == "review") == waiting
    with isolatedPostgres._connect(setup_url) as connection:
        decided = connection.execute("select decision, count(*) as rows from"
                                     " library.local_album_musicbrainz_correction_decisions group by decision").fetchall()
    assert [(row["decision"], row["rows"]) for row in decided] == [("approved", waiting)], \
        "an automatic change is automatic again: a library that shows only is not written by it"
    # The same comparison again, as after a scan, keeps it.
    repository.refresh(observed_at=clock["now"] + timedelta(minutes=1))
    assert shown() == applied and ("auto", "undone") not in states()
    assert decide_album(service, "redo", "rel-cedar", "applied") == 0


def _release_titles(connection, first, second="Song 2"):
    """The release looked up again, with these titles: each look-up has a later time, so its album is compared again."""
    connection.execute("update integration.musicbrainz_releases set media = %s,"
                       " refreshed_at = refreshed_at + interval '1 minute' where mbid = %s",
                       (json.dumps([_medium(1, (first, "Amberline"), (second, "Amberline", "Guest Singer"))]), RELEASE))


def _titles(repository):
    return sorted((row["track_number"], row["proposed_value"], row["mode"], row["state"])
                  for row in repository.album_rows(album_key="rel-cedar") if row["field"] == "title")


def _shown_titles(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        return {row["track_key"]: row["corrected_title"] for row in connection.execute(
            "select track_key, corrected_title from library.local_tracks where track_key like 'rel-cedar-%'")}


def test_after_an_undo_another_value_for_the_same_title_waits_and_is_not_shown_until_approved(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    repository.refresh(observed_at=NOW)
    assert _titles(repository) == [(1, "Don’t Wander", "auto", "applied")]
    assert decide_album(service, "undo", "rel-cedar", "applied") == 1

    with isolatedPostgres._connect(setup_url) as connection:
        _release_titles(connection, "Don’t WANDER")
    repository.refresh(observed_at=NOW + timedelta(minutes=2))

    assert _titles(repository) == [(1, "Don’t WANDER", "review", "pending")], "it never applies by itself"
    assert _shown_titles(setup_url)["rel-cedar-1"] is None, "nor is it shown in place of the tag the user kept"
    decide_album(service, "approve", "rel-cedar", "review")
    assert _shown_titles(setup_url)["rel-cedar-1"] == "Don’t WANDER"

    # The value first undone, proposed again: still undone.
    with isolatedPostgres._connect(setup_url) as connection:
        _release_titles(connection, "Don’t Wander")
    repository.refresh(observed_at=NOW + timedelta(minutes=3))
    assert _titles(repository) == [(1, "Don’t Wander", "auto", "undone")]


@pytest.mark.parametrize("named", [True, False])
def test_an_undo_follows_its_song_when_the_albums_songs_change_places(monkeypatch, named):
    setup_url, repository, _ids = _corrections(monkeypatch)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_tracks set title = 'song 2' where track_key = 'rel-cedar-2'")
    repository.refresh(observed_at=NOW)
    assert _titles(repository) == [(1, "Don’t Wander", "auto", "applied"), (2, "Song 2", "auto", "applied")]
    first = next(row for row in repository.album_rows(album_key="rel-cedar")
                 if row["field"] == "title" and row["track_number"] == 1)
    assert service.decide_rows(rows=[{"album_key": "rel-cedar", **{field: first[field] for field in (
        "field", "disc_number", "track_number", "current_value", "proposed_value")}}],
        action="undo", section="applied", actor_account_id=None) == 1

    with isolatedPostgres._connect(setup_url) as connection:
        track = connection.execute("select id from library.local_tracks where track_key = 'rel-cedar-1'").fetchone()["id"]
        stored = connection.execute("select local_track_id from library.local_album_musicbrainz_correction_decisions"
                                    " where field = 'title'").fetchone()
        assert stored["local_track_id"] == track, "kept with the decision"
        if not named:
            # Decided before decisions kept their track: named at a comparison before the songs change places.
            connection.execute("update library.local_album_musicbrainz_correction_decisions set local_track_id = null")
            _release_titles(connection, "Don’t Wander")
            connection.commit()
            repository.refresh(observed_at=NOW + timedelta(minutes=1))
        # The two songs change places, on the release too.
        connection.execute("update library.local_tracks set track_number = 3 - track_number"
                           " where track_key in ('rel-cedar-1', 'rel-cedar-2')")
        _release_titles(connection, "Song 2", "Don’t Wander")
    repository.refresh(observed_at=NOW + timedelta(minutes=2))

    assert _titles(repository) == [(1, "Song 2", "auto", "applied"), (2, "Don’t Wander", "auto", "undone")]
    assert _shown_titles(setup_url) == {"rel-cedar-1": None, "rel-cedar-2": "Song 2"}


@pytest.mark.parametrize("again", ["looked up again", "marked under new rules"])
def test_changes_stored_without_their_song_get_it_when_the_same_album_is_compared_again(monkeypatch, again):
    setup_url, repository, _ids = _corrections(monkeypatch)
    rules = f"'rules-{corrections_store.COMPARE_RULES_VERSION}'"
    older = corrections_store._SIGNATURES_SQL.replace(rules, "'rules-17'")
    assert older != corrections_store._SIGNATURES_SQL

    def stored(columns):
        with isolatedPostgres._connect(setup_url) as connection:
            return [tuple(row.values()) for row in connection.execute(
                f"select {columns} from library.local_album_musicbrainz_correction_rows"
                " order by album_key, field, disc_number, track_number, proposed_value").fetchall()]

    def run(sql):
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute(sql)

    changes = ("album_key, field, disc_number, track_number, current_value, proposed_value, kind, mode, applied_at,"
               " local_track_id, search_text")
    with monkeypatch.context() as before:
        before.setattr(corrections_store, "_SIGNATURES_SQL", older)
        assert repository.refresh(observed_at=NOW) == 2
        named, unchanged = stored("song_track_id"), stored(changes)
        assert any(song for (song,) in named)
        run("update library.local_album_musicbrainz_correction_rows set song_track_id = null")
        run("insert into library.musicbrainz_correction_refresh_marks (album_id) select id from library.local_albums")
        assert repository.refresh(observed_at=NOW) == 0, "an album whose signature holds keeps its rows"
        assert not any(song for (song,) in stored("song_track_id"))
        if again == "looked up again":  # Under the same rules: the same release, only its look-up is later.
            run("update integration.musicbrainz_releases set refreshed_at = refreshed_at + interval '1 day'")
            assert repository.refresh(observed_at=NOW + timedelta(days=1)) == 2
    if again == "marked under new rules":
        run("insert into library.musicbrainz_correction_refresh_marks (album_id) select id from library.local_albums")
        assert repository.refresh(observed_at=NOW + timedelta(days=1)) == 2

    assert stored("song_track_id") == named
    assert stored(changes) == unchanged, "the changes themselves, and since when they apply, are the same"


def test_two_undone_songs_that_change_places_keep_each_its_own_undo_and_its_own_clearing(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_tracks set title = 'song 2' where track_key = 'rel-cedar-2'")
    repository.refresh(observed_at=NOW)

    def change(track):
        row = next(row for row in repository.album_rows(album_key="rel-cedar")
                   if row["field"] == "title" and row["track_number"] == track)
        return {"album_key": "rel-cedar", **{field: row[field] for field in (
            "field", "disc_number", "track_number", "current_value", "proposed_value")}}

    def listed():
        page = _kind_page(repository, section="applied", kind="case", after=None, limit=50)
        return [(row["track_number"], row["proposed_value"], row["state"])
                for album in page if album["album_key"] == "rel-cedar" for row in album["rows"]]

    # The first song is undone and cleared from the queue; the second, cleared with it, is undone from Log History after
    # that, which lists it again.
    assert service.decide_rows(rows=[change(1)], action="undo", section="applied", actor_account_id=None) == 1
    service.clear_applied(actor_account_id=None)
    assert listed() == []
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums"
                                        " where album_key = 'rel-cedar'").fetchone()["library_id"]
        # The put-back file is indexed: its album is compared with the undo.
        connection.execute("update library.local_album_musicbrainz_corrections set signature = 'put back'")
    assert repository.undo_written(library_id=library_id, rows=[change(2)], actor_account_id=None, observed_at=NOW) == 1
    assert listed() == [(2, "Song 2", "undone")]

    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_tracks set track_number = 3 - track_number"
                           " where track_key in ('rel-cedar-1', 'rel-cedar-2')")
        _release_titles(connection, "Song 2", "Don’t Wander")
    repository.refresh(observed_at=NOW + timedelta(minutes=2))

    assert _titles(repository) == [(1, "Song 2", "auto", "undone"), (2, "Don’t Wander", "auto", "undone")]
    assert _shown_titles(setup_url) == {"rel-cedar-1": None, "rel-cedar-2": None}
    assert listed() == [(1, "Song 2", "undone")], "the cleared one stays cleared at its new place"
    with isolatedPostgres._connect(setup_url) as connection:
        for table in ("decisions", "clears"):
            assert connection.execute(
                f"select track_number, current_value from library.local_album_musicbrainz_correction_{table}"
                " where album_key = 'rel-cedar' and field = 'title' order by track_number").fetchall() == [
                {"track_number": 1, "current_value": "song 2"}, {"track_number": 2, "current_value": "don't wander"}], table


class _Recorded:
    """A connection that keeps the statements it runs."""

    def __init__(self, connection, statements):
        self._connection, self._statements = connection, statements

    def execute(self, sql, params=None):
        self._statements.append(" ".join(str(sql).split()).lower())
        return self._connection.execute(sql, params)

    def __enter__(self):
        self._connection.__enter__()
        return self

    def __exit__(self, *error):
        return self._connection.__exit__(*error)

    def __getattr__(self, name):
        return getattr(self._connection, name)


def test_a_comparison_of_albums_without_a_decision_reads_the_decisions_once_and_writes_none(monkeypatch):
    setup_url, _repository, _ids = _corrections(monkeypatch)
    statements = []
    repository = MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url},
        connect=lambda _url: _Recorded(isolatedPostgres._connect(setup_url), statements))

    assert repository.refresh(observed_at=NOW) == 2

    table = "library.local_album_musicbrainz_correction_decisions"
    # As before decisions followed their songs: one read for the batch, by the albums' keys.
    assert len([sql for sql in statements if sql.startswith("select") and f"from {table} where" in sql]) == 1
    assert [sql for sql in statements if any(
        write in sql for write in (f"delete from {table}", f"insert into {table}", f"update {table}",
                                   "jsonb_populate_recordset"))] == []


def test_an_undo_from_log_history_sticks_through_the_next_comparison_and_write(monkeypatch):
    # A write of an automatic change, then its undo from Log History: the file holds the old value again, and the
    # next lookup and Write to files leave it, as after the Edits Queue's own Undo.
    from music_app.services.musicbrainz_history_undo import record_write_rows

    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _store_group(connection)
        connection.execute("update library.local_tracks set title = 'don''t wander' where track_key = 'rel-cedar-1'")
        second = connection.execute("select title from library.local_tracks where track_key = 'rel-cedar-2'").fetchone()
        album = connection.execute("select title from library.local_albums where album_key = 'rel-cedar'").fetchone()
        _store_release(connection, RELEASE, album["title"], _credit("Amberline"),
                       [_medium(1, ("Don’t Wander", "Amberline"), (second["title"], "Amberline"))])
        _decide(connection, "rel-cedar")
        library_id = connection.execute("select library_id from library.local_albums where album_key = 'rel-cedar'"
                                        ).fetchone()["library_id"]
        connection.execute("insert into library.local_track_files (track_id, private_path, metadata)"
                           " select id, 'C:/Music/' || track_key || '.flac', '{\"scan_cache\": {\"stale\": false}}'::jsonb"
                           " from library.local_tracks")
    library_writes_tags(setup_url, True)  # "Write in tags": automatic changes are written.
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}
    repository = MusicBrainzCorrectionsPostgresRepository(config, connect=lambda _url: isolatedPostgres._connect(setup_url))

    def set_title(title):
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute("update library.local_tracks set title = %s where track_key = 'rel-cedar-1'", (title,))
            connection.execute("update library.local_album_musicbrainz_corrections set signature = 'stale'")
        repository.refresh(observed_at=NOW)

    def writes():
        return [(row["field"], row["track_number"]) for row in repository.album_write(album_key="rel-cedar")["rows"]]

    repository.refresh(observed_at=NOW)
    [written] = [row for row in repository.album_rows(album_key="rel-cedar") if row["mode"] == "auto"]
    record_write_rows(config, library_id=library_id, undo_ref="tags:1", rows=[written], album_key="rel-cedar",
                      connect=lambda _url: isolatedPostgres._connect(setup_url))
    set_title(written["proposed_value"])  # Written to the file.
    set_title(written["current_value"])  # Put back by the undo's Edit Tags save.
    assert writes() == [("title", 1)], "without its decision the next Write to files writes the value again"

    with isolatedPostgres._connect(setup_url) as connection:
        rows = [dict(row) for row in connection.execute(
            "select album_key, field, disc_number, track_number, current_value, proposed_value"
            " from library.musicbrainz_write_rows where undo_ref = 'tags:1'").fetchall()]
    assert repository.undo_written(library_id=library_id, rows=rows, actor_account_id=None, observed_at=NOW) == 1
    set_title(written["current_value"])  # The next lookup compares the album again.
    assert [row[-1] for row in _rows(repository, "rel-cedar")] == ["undone"]
    assert writes() == [], "the next Write to files leaves the old value"
    assert repository.undo_written(library_id=library_id, rows=rows, actor_account_id=None, observed_at=NOW) == 1, \
        "a second undo (its record failed) records the same decision again"


def test_a_written_change_cleared_from_the_queue_is_listed_again_as_undone_when_log_history_undoes_it(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    library_writes_tags(setup_url, True)
    repository.refresh(observed_at=NOW)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    [written] = [row for row in repository.album_rows(album_key="rel-cedar") if row["mode"] == "auto"]
    assert service.clear_applied(actor_account_id=None) > 0
    assert service.edits_queue(section="applied")["kinds"] == []
    library_id = service._repository.album_write(album_key="rel-cedar")["library_id"]

    later = NOW + timedelta(minutes=5)
    assert repository.undo_written(library_id=library_id, actor_account_id=None, observed_at=later, rows=[
        {**{name: written[name] for name in ("field", "disc_number", "track_number", "current_value",
                                             "proposed_value")}, "album_key": "rel-cedar"}]) == 1

    listed = _queue(service, "applied", written["kind"])
    assert list(listed.values()) == ["undone"], "only the change taken back is listed again"
    assert [(group["kind"], group["rows"]) for group in service.edits_queue(section="applied")["kinds"]] == [
        (written["kind"], 1)]
    # Clear applied takes it off the list again, and it stays off.
    service = MusicBrainzCorrectionService(repository, now=lambda: later + timedelta(minutes=5))
    assert service.clear_applied(actor_account_id=None) == 1
    repository.refresh(observed_at=later + timedelta(minutes=6))
    assert service.edits_queue(section="applied")["kinds"] == []


def test_a_written_change_is_listed_as_undone_as_soon_as_log_history_undid_it(monkeypatch):
    # The page reads the queue once the undo answers: the background comparison, a second after the save, is too late.
    # The app compares by its own role, which may do less than the tables' owner.
    setup_url, _repository, _ids = _corrections(monkeypatch)
    app_url = isolatedPostgres.resolve_isolated_database_urls()[1]
    repository = MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": app_url}, connect=lambda _url: isolatedPostgres._connect(app_url))
    library_writes_tags(setup_url, True)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)

    def save_title(title):
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute("update library.local_tracks set title = %s where album_id = (select id from"
                               " library.local_albums where album_key = 'rel-cedar') and track_number = %s",
                               (title, written["track_number"]))
            connection.execute("update library.local_album_musicbrainz_corrections set signature = 'stale'"
                               " where album_key = 'rel-cedar'")

    repository.refresh(observed_at=NOW)
    [written] = [row for row in repository.album_rows(album_key="rel-cedar")
                 if row["mode"] == "auto" and row["field"] == "title"]
    library_id = repository.album_write(album_key="rel-cedar")["library_id"]
    service.clear_applied(actor_account_id=None)
    save_title(written["proposed_value"])
    repository.refresh(observed_at=NOW)
    assert written["current_value"] not in {row["current_value"] for row in repository.album_rows(album_key="rel-cedar")}

    save_title(written["current_value"])  # Put back by the undo's Edit Tags save; nothing compared it yet.
    assert repository.undo_written(library_id=library_id, actor_account_id=None, observed_at=NOW, rows=[
        {**{name: written[name] for name in ("field", "disc_number", "track_number", "current_value",
                                             "proposed_value")}, "album_key": "rel-cedar"}]) == 1
    assert list(_queue(service, "applied", written["kind"]).values()) == ["undone"]


def test_an_undone_album_field_of_a_cue_sheet_write_sticks_through_the_next_comparison_and_write(monkeypatch):
    # Corrections written into a CUE sheet also save the album's own fields to its album; once the undo puts them
    # back, the next lookup and Write to files leave the old album title.
    from music_app.services.musicbrainz_history_undo import record_write_rows

    setup_url, _repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums where album_key = 'rel-cedar'"
                                        ).fetchone()["library_id"]
        connection.execute("insert into library.local_track_files (track_id, private_path, metadata)"
                           " select id, 'C:/Music/' || track_key || '.flac', '{\"scan_cache\": {\"stale\": false}}'::jsonb"
                           " from library.local_tracks")
    library_writes_tags(setup_url, True)
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}
    repository = MusicBrainzCorrectionsPostgresRepository(config, connect=lambda _url: isolatedPostgres._connect(setup_url))

    def set_album(title):
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute("update library.local_albums set title = %s where album_key = 'rel-cedar'", (title,))
            connection.execute("update library.local_album_musicbrainz_corrections set signature = 'stale'")
        repository.refresh(observed_at=NOW)

    def written_fields():
        return {row["field"] for row in repository.album_write(album_key="rel-cedar")["rows"]}

    set_album("amber cedar")
    [written] = [row for row in repository.album_rows(album_key="rel-cedar") if row["field"] == "album"]
    decide_all(MusicBrainzCorrectionService(repository, now=lambda: NOW), action="approve", section="review")
    record_write_rows(config, library_id=library_id, undo_ref="cue_tags:1", rows=[written], album_key="rel-cedar",
                      connect=lambda _url: isolatedPostgres._connect(setup_url))
    set_album(written["proposed_value"])  # Saved to the image's album with the sheet.
    set_album(written["current_value"])  # Put back by the undo.
    assert "album" in written_fields(), "without its decision the next Write to files writes the value again"

    with isolatedPostgres._connect(setup_url) as connection:
        rows = [dict(row) for row in connection.execute(
            "select album_key, field, disc_number, track_number, current_value, proposed_value"
            " from library.musicbrainz_write_rows where undo_ref = 'cue_tags:1'").fetchall()]
    assert repository.undo_written(library_id=library_id, rows=rows, actor_account_id=None, observed_at=NOW) == 1
    set_album(written["current_value"])  # The next lookup compares the album again.
    assert [row[-1] for row in _rows(repository, "rel-cedar") if row[0] == "album"] == ["undone"]
    assert "album" not in written_fields(), "the next Write to files leaves the old album title"


def test_a_disc_takes_its_number_on_every_song_once_the_library_holds_another_disc_of_its_release(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        # Song 2 is the album's own: the box set's second disc does not list it.
        connection.execute("update integration.musicbrainz_releases set media = %s where mbid = %s", (json.dumps(
            [_medium(1, ("Don’t Wander", "Amberline"), ("Song 2", "Amberline")), _medium(2, ("Song 1", "Amberline"))]), BOX))
    repository.refresh(observed_at=NOW)
    assert not _disc_rows(repository, "rel-harbor")

    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_album_musicbrainz_releases set release_mbid = %s, disc_position = 1"
                           " where album_key = 'rel-cedar'", (BOX,))
    repository.refresh(observed_at=NOW)

    assert [(row["track_number"], row["proposed_value"], row["state"]) for row in repository.album_rows(
        album_key="rel-harbor") if row["field"] == "disc_number"] == [(1, "2", "applied"), (2, "2", "applied")]


def _rows(repository, album_key):
    return [(row["field"], row["current_value"], row["proposed_value"], row["kind"], row["mode"], row["state"])
            for row in repository.album_rows(album_key=album_key)]


def test_refresh_stores_each_difference_with_its_kind_and_mode(monkeypatch):
    _setup_url, repository, _ids = _corrections(monkeypatch)

    assert repository.refresh(observed_at=NOW) == 2

    assert _rows(repository, "rel-cedar") == [
        ("title", "don't wander", "Don’t Wander", "case", "auto", "applied"),
        ("artist", "Amberline", "Amberline & Guest Singer", "track_artist_joined", "review", "pending")]
    # Disc 2 of the box set, whose other disc the library does not hold, takes no disc number.
    assert _rows(repository, "rel-harbor") == [("album", "Harbor Field", "The Harbour Field", "album_title", "review", "pending")]
    summaries = {row["album_key"]: row for row in repository.list_summaries()["items"]}
    assert (summaries["rel-cedar"]["auto_count"], summaries["rel-cedar"]["review_count"]) == (1, 1)
    assert repository.refresh(observed_at=NOW) == 0, "nothing changed: nothing is compared again"


def _waiting_and_automatic(monkeypatch):
    """rel-harbor's album title waits for approval; rel-cedar's only change, a case difference, is applied
    automatically; rel-else has no release."""
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at) values (%s, 'Amber Cedar', %s)",
            (GROUP, NOW))
        # Only a case difference: applied automatically, nothing waits.
        connection.execute("update library.local_tracks set title = 'don''t wander' where track_key = 'rel-cedar-1'")
        _store_release(connection, RELEASE, "Amber Cedar", _credit("Amberline"),
                       [_medium(1, ("Don’t Wander", "Amberline"), ("Song 2", "Amberline"))])
        _decide(connection, "rel-cedar")
        # The box set's album title waits for approval beside its automatic disc numbers: the matcher holds back.
        _store_release(connection, BOX, "The Harbour Field", _credit("Amberline"),
                       [_medium(1, ("Wrong", "Amberline")), _medium(2, ("Song 1", "Amberline"), ("Song 2", "Amberline"))])
        _decide(connection, "rel-harbor", release=BOX, disc_position=2, tier="cautious")
        _decide(connection, "rel-else", state="release_group")
    return setup_url, MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))


def test_every_album_with_a_change_waiting_for_approval_is_labelled_data_correction_needed_and_no_other(monkeypatch):
    # The matcher's notification counts the albums with a change waiting for approval and opens Problematic Files
    # filtered to "Data Correction Needed": each of those albums carries the label in the persisted index, and an
    # album whose changes were all applied automatically carries none.
    from music_app.services import musicbrainz_problem_labels as labels

    setup_url, repository = _waiting_and_automatic(monkeypatch)
    repository.refresh(observed_at=NOW)

    keys = ("rel-cedar", "rel-harbor", "rel-else")
    rows = {key: repository.album_rows(album_key=key) for key in keys}
    waiting = {key for key, found in rows.items() if any((row["mode"], row["state"]) == ("review", "pending") for row in found)}
    automatic = {key for key, found in rows.items() if found} - waiting
    assert (waiting, automatic) == ({"rel-harbor"}, {"rel-cedar"})
    with isolatedPostgres._connect(setup_url) as connection:
        # Each album's labels as the Problematic Files index reads them; an album with none has no row. The listed
        # albums take an alias of their own, as the index's do: the labels statement names its albums ``albums``.
        found = labels.labels_by_album(connection.execute(
            "select listed.album_key, " + labels.album_labels_column(library_id="listed.library_id", album_id="listed.id")
            + " as musicbrainz_labels from library.local_albums listed where listed.album_key = any(%(keys)s)",
            {"keys": list(keys), **labels.LABEL_PARAMETERS}).fetchall())
    labelled = {album["album_key"] for album in found.values()
                if labels.DATA_CORRECTION_LABEL in labels.label_item({"problem_reasons": []}, album)["problem_reasons"]}
    assert labelled == waiting
    assert repository.list_summaries()["total"] == len(waiting), "the filter's count is the albums waiting"


def test_a_refresh_that_finds_a_new_change_waiting_for_approval_raises_one_notification(monkeypatch):
    # One notification when a refresh finds albums with a new change waiting for approval; none for automatic
    # fixes alone, none when nothing is new, one for several albums, and the reviewer's own decisions raise none.
    setup_url, repository = _waiting_and_automatic(monkeypatch)
    later, latest = NOW + timedelta(minutes=5), NOW + timedelta(minutes=9)
    assert repository.matcher_notice() is None

    repository.refresh(observed_at=NOW)
    assert repository.matcher_notice() == {"raised_at": NOW, "albums": 1}, "rel-harbor waits; rel-cedar is automatic"
    assert repository.dismiss_matcher_notice(observed_at=later) is True
    assert repository.matcher_notice() is None
    assert repository.dismiss_matcher_notice(observed_at=later) is False, "nothing left to dismiss"

    with isolatedPostgres._connect(setup_url) as connection:
        # Compared again with nothing new: rel-harbor still waits, as before.
        connection.execute("update library.local_album_musicbrainz_corrections set signature = 'stale'")
        ids = [row["id"] for row in connection.execute(
            "select id from library.local_albums where album_key in ('rel-harbor', 'rel-cedar')").fetchall()]
    assert repository.refresh(album_ids=ids, observed_at=later) == 2
    assert repository.matcher_notice() is None, "a refresh that finds nothing new sends none"

    service = MusicBrainzCorrectionService(repository, now=lambda: later)
    assert decide_album(service, "undo", "rel-cedar", "applied") == 1
    assert repository.matcher_notice() is None, "the reviewer's own undo raises none"

    with isolatedPostgres._connect(setup_url) as connection:
        # Both albums are new to the comparison: rel-harbor waits again, and rel-cedar now holds an undone change.
        # Their counts go too: they belong to the album since 0769, no longer to its comparison.
        connection.execute("delete from library.local_album_musicbrainz_corrections")
        connection.execute("delete from library.local_album_musicbrainz_correction_groups")
    repository.refresh(album_ids=ids, observed_at=latest)
    assert repository.matcher_notice() == {"raised_at": latest, "albums": 2}, "one notification for several albums"
    with isolatedPostgres._connect(setup_url) as connection:
        assert connection.execute("select count(*) as n from ops.musicbrainz_correction_notices").fetchone()["n"] == 1


def test_0423_raises_no_notification_for_changes_that_were_already_waiting(monkeypatch):
    # The migration infers nothing from existing data: corrections waiting before it never raise a notification,
    # also when a later refresh compares their albums again.
    setup_url, repository = _waiting_and_automatic(monkeypatch)
    repository.refresh(observed_at=NOW)
    sql = (__import__("pathlib").Path(__file__).resolve().parents[2] / "migrations" / "postgres"
           / "0423_create_musicbrainz_correction_notices.sql").read_text(encoding="utf-8")
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("drop table ops.musicbrainz_correction_notices")  # the database before 0423
        connection.execute(sql)
        assert connection.execute("select count(*) as n from ops.musicbrainz_correction_notices").fetchone()["n"] == 0
        connection.execute("update library.local_album_musicbrainz_corrections set signature = 'stale'")
        ids = [row["id"] for row in connection.execute(
            "select id from library.local_albums where album_key in ('rel-harbor', 'rel-cedar')").fetchall()]

    assert repository.refresh(album_ids=ids, observed_at=NOW + timedelta(minutes=1)) == 2
    assert repository.matcher_notice() is None


def test_undo_is_remembered_and_a_refresh_never_reapplies_it(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    repository.refresh(observed_at=NOW)

    assert decide_album(service, "undo", "rel-cedar", "applied") == 1
    with isolatedPostgres._connect(setup_url) as connection:
        # A tag edit elsewhere on the album makes the refresh compare it again.
        connection.execute("update library.local_tracks set title = 'song 2' where track_key = 'rel-cedar-2'")
    assert repository.refresh(observed_at=NOW) == 1

    assert _rows(repository, "rel-cedar")[0][-1] == "undone"
    with isolatedPostgres._connect(setup_url) as connection:
        tracks = connection.execute("select title from library.local_tracks where track_key = 'rel-cedar-1'").fetchall()
    assert [row["title"] for row in tracks] == ["don't wander"], "nothing writes tags"


def _touched_albums(repository):
    """The albums each decision stores again, as the repository names them."""
    touched = []
    store = repository._store_derived
    repository._store_derived = lambda connection, album_keys: (touched.append(tuple(album_keys)),
                                                               store(connection, album_keys))[1]
    return touched


def test_on_an_unsure_match_a_placeholder_shows_the_release_s_name_at_once_and_is_written_once_approved(monkeypatch):
    # "Unknown Artist" and "Track 01" name nothing, so the release's names show although its match waits. The album's
    # own title is a name: another one is not shown before it is approved.
    setup_url, _repository, ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_artists set name = 'Unknown Artist' where id = %s", (ids["amber"],))
        connection.execute("update library.local_tracks set title = 'Track 01' where track_key = 'rel-cedar-1'")
        _store_release(connection, RELEASE, "Silver Window", _credit("Amberline"),
                       [_medium(1, ("Sail Out", "Amberline"), ("Song 2", "Amberline"))])
        _decide(connection, "rel-cedar", tier="cautious")
    repository = MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    assert repository.refresh(observed_at=NOW) == 1

    assert set(_rows(repository, "rel-cedar")) == {
        ("album", "Amber Cedar", "Silver Window", "album_title", "review", "pending"),
        ("album_artist", "Unknown Artist", "Amberline", "placeholder", "review", "pending"),
        ("artist", "Unknown Artist", "Amberline", "placeholder", "auto", "applied"),
        ("title", "Track 01", "Sail Out", "placeholder", "auto", "applied")}

    def shown():
        with isolatedPostgres._connect(setup_url) as connection:
            row = connection.execute("select corrected_album_artist, corrected_title from library.local_albums"
                                     " where album_key = 'rel-cedar'").fetchone()
        return row["corrected_album_artist"], row["corrected_title"]

    def written():
        return {row["field"] for row in repository.album_write(album_key="rel-cedar")["rows"]} & {"album", "album_artist"}

    assert shown() == ("Amberline", None)
    library_writes_tags(setup_url, True)
    assert written() == set(), "what waits is not written"
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    assert decide_all(service, action="approve", section="review") == 2
    assert shown() == ("Amberline", "Silver Window")
    assert written() == {"album", "album_artist"}


def library_writes_tags(setup_url, on: bool) -> None:
    """Store the library's Data Corrections setting: "Write in tags" (on) or Display only."""
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into library.library_root_settings (library_id, settings_payload)"
            " select id, jsonb_build_object('metadata_corrections', %s::text) from library.libraries"
            " where library_kind = 'local' and name = 'Local Library'"
            " on conflict (library_id) do update set settings_payload = library.library_root_settings.settings_payload"
            "   || excluded.settings_payload", ("write_tags" if on else "display_only",))


def _decided_albums(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        return {row["album_key"] for row in connection.execute(
            "select distinct album_key from library.local_album_musicbrainz_correction_decisions").fetchall()}


def test_approve_all_approves_every_waiting_row_and_touches_only_the_albums_it_approves(monkeypatch):
    # Approve all covers every waiting row, artist changes and albums under review whole
    # included, and reads and writes only the albums it approves, nothing else in the library.
    setup_url, repository, _ids = _corrections(monkeypatch)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    repository.refresh(observed_at=NOW)
    touched = _touched_albums(repository)

    assert decide_all(service, action="approve", section="review") == 2, \
        "Approve all approves the album title and the artist change"

    assert touched == [("rel-cedar", "rel-harbor")], "only the two albums with a waiting row are stored again"
    assert _decided_albums(setup_url) == {"rel-cedar", "rel-harbor"}, "and only they get decisions"
    assert {row[3]: row[-1] for row in _rows(repository, "rel-cedar")} == {"case": "applied",
                                                                           "track_artist_joined": "applied"}
    assert _rows(repository, "rel-harbor")[0][-1] == "applied", "an album shows its approved rows as applied"


def test_undoing_a_waiting_change_is_remembered_and_a_refresh_keeps_it(monkeypatch):
    _setup_url, repository, _ids = _corrections(monkeypatch)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    repository.refresh(observed_at=NOW)

    assert decide_album(service, "undo", "rel-cedar", "review") == 1
    repository.refresh(observed_at=NOW)

    assert {row[3]: row[-1] for row in _rows(repository, "rel-cedar")} == {"case": "applied", "track_artist_joined": "undone"}
    # Undone while it waited, it stays listed where it was.
    assert set(_queue(service, "review", "track_artist_joined").values()) == {"undone"}


def _queue(service, section, kind):
    return {(row["field"], row["track_number"], row["track_title"]): row["state"]
            for album in service.edits_queue_page(section=section, kind=kind, after=None, limit=50)["albums"]
            for row in album["rows"]}


def test_clear_applied_hides_applied_and_undone_rows_keeps_waiting_ones_and_still_writes_the_unwritten(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    _disc_beside_its_main_album(setup_url)
    library_writes_tags(setup_url, True)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    repository.refresh(observed_at=NOW)
    applied = {group["kind"] for group in service.edits_queue(section="applied")["kinds"]}
    assert applied and service.edits_queue(section="review")["write_count"] == 3

    cleared = service.clear_applied(actor_account_id=None)

    assert cleared == 3
    assert service.edits_queue(section="applied")["kinds"] == [], "the applied section is empty"
    assert all(_queue(service, "applied", kind) == {} for kind in applied)
    waiting = {group["kind"]: group["rows"] for group in service.edits_queue(section="review")["kinds"]}
    assert waiting == {"album_title": 1, "track_artist_joined": 1}, "rows waiting for approval are untouched"
    assert service.edits_queue(section="review")["write_count"] == 3, "Write to files still writes them"
    with isolatedPostgres._connect(setup_url) as connection:
        kept = connection.execute(
            "select count(*) as rows from library.local_album_musicbrainz_correction_rows").fetchone()
        stamped = connection.execute(
            "select count(*) as rows, bool_and(cleared_at = %s) as stamped"
            " from library.local_album_musicbrainz_correction_clears", (NOW,)).fetchone()
    assert kept["rows"] > 0, "no correction is deleted"
    assert (stamped["rows"], stamped["stamped"]) == (3, True)

    # Cleared once: a recompare keeps them cleared, and clearing again clears nothing.
    repository.refresh(observed_at=NOW)
    assert service.edits_queue(section="applied")["kinds"] == [] and service.clear_applied(actor_account_id=None) == 0
    # Undo all no longer reaches a cleared row.
    assert decide_all(service, action="undo", section="applied") == 0


def test_clear_applied_finds_the_cleared_rows_by_their_key():
    # The queue's reads skip a cleared row by its change, through the clears' primary key: no scan.
    with open("migrations/postgres/0459_add_musicbrainz_one_file_albums.sql", encoding="utf-8") as migration:
        sql = migration.read()
    assert "primary key (library_id, album_key, field, disc_number, track_number, current_value, proposed_value)" in \
        sql.split("local_album_musicbrainz_correction_clears", 1)[1]


def test_an_approved_row_waits_solid_until_written_counts_toward_write_and_approval_can_be_cleared(monkeypatch):
    # Approve keeps the row under "Waiting for approval", marked approved, and Write to files counts it
    # with the automatic rows ("Write in tags"); clicking Approve again clears the approval; Undo all of a section
    # undoes its rows.
    setup_url, repository, _ids = _corrections(monkeypatch)
    _disc_beside_its_main_album(setup_url)
    library_writes_tags(setup_url, True)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    repository.refresh(observed_at=NOW)
    queue = service.edits_queue(section="review")
    waiting = {group["kind"]: group["rows"] for group in queue["kinds"]}
    assert waiting == {"album_title": 1, "track_artist_joined": 1} and queue["write_count"] == 3, \
        "the automatic case and disc number rows are written; nothing waiting is yet"
    artist = {"album_key": "rel-cedar", "field": "artist", "disc_number": 1, "track_number": 2,
              "current_value": "Amberline", "proposed_value": "Amberline & Guest Singer"}
    assert _queue(service, "review", "track_artist_joined") == {("artist", 2, "Song 2"): "pending"}, \
        "a track row names its track by its tag title"

    assert service.decide_rows(action="approve", section="review", rows=[artist], actor_account_id=None) == 1
    assert _queue(service, "review", "track_artist_joined") == {("artist", 2, "Song 2"): "approved"}
    assert service.edits_queue(section="review")["write_count"] == 4
    assert service.decide_rows(action="approve", section="review", rows=[artist], actor_account_id=None) == 0, \
        "an approved row is not approved twice"

    assert service.decide_rows(action="unapprove", section="review", rows=[artist], actor_account_id=None) == 1
    assert _queue(service, "review", "track_artist_joined") == {("artist", 2, "Song 2"): "pending"}
    assert service.edits_queue(section="review")["write_count"] == 3

    assert decide_all(service, action="undo", section="applied") == 3
    assert service.edits_queue(section="applied")["write_count"] == 0
    assert set(_queue(service, "applied", "case").values()) == {"undone"}, \
        "undone automatic rows stay listed in the history"
    assert decide_all(service, action="undo", section="review") == 2
    # Undone while they waited, they stay listed where they were.
    assert {state for group in service.edits_queue(section="review")["kinds"]
            for state in _queue(service, "review", group["kind"]).values()} == {"undone"}


def test_the_guard_sends_an_album_to_review_whole_and_ambiguous_pairing_compares_no_tracks_and_fixes_its_title(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        # Half the titles change substantially.
        connection.execute("update library.local_tracks set title = 'The Window' where track_key = 'rel-harbor-1'")
        connection.execute("update library.local_albums set title = 'amber cedar' where album_key = 'rel-cedar'")
        connection.execute("update library.local_album_musicbrainz_releases set match_quality = 'ambiguous',"
                           " track_order_differs = true where album_key = 'rel-cedar'")
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    repository.refresh(observed_at=NOW)

    summaries = {row["album_key"]: row for row in repository.list_summaries()["items"]}
    assert summaries["rel-harbor"]["review_whole"] is True and summaries["rel-harbor"]["auto_count"] == 0
    assert {row[4] for row in _rows(repository, "rel-harbor")} == {"review"}
    # The album's own title, spelled otherwise, is no question of which song is which.
    assert "rel-cedar" not in summaries
    assert _rows(repository, "rel-cedar") == [("album", "amber cedar", "Amber Cedar", "case", "auto", "applied")]
    assert "whole_album" in {group["kind"] for group in service.edits_queue(section="review")["kinds"]}
    touched = _touched_albums(repository)
    assert decide_all(service, action="approve", section="review") == \
        len(_rows(repository, "rel-harbor")), "Approve all approves albums under review whole too"
    assert touched == [("rel-harbor",)]
    assert {row[-1] for key in ("rel-cedar", "rel-harbor") for row in _rows(repository, key)} == {"applied"}, \
        "an album shows its approved rows as applied"


def test_an_ambiguous_album_without_differences_refreshes_and_needs_no_correction(monkeypatch):
    # A stored "needed" group counts the album's rows, and a group never has none.
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_albums set title = 'The Harbour Field' where album_key = 'rel-harbor'")
        connection.execute("update library.local_album_musicbrainz_releases set match_quality = 'ambiguous',"
                           " track_order_differs = true where album_key = 'rel-harbor'")

    repository.refresh(observed_at=NOW)

    with isolatedPostgres._connect(setup_url) as connection:
        assert connection.execute("select count(*) as n from library.musicbrainz_correction_refresh_marks"
                                  ).fetchone()["n"] == 0, "no album's refresh failed"
    assert "rel-harbor" not in {row["album_key"] for row in repository.list_summaries()["items"]}
    assert _rows(repository, "rel-harbor") == []


def test_without_substantial_title_changes_the_guard_stays_off_and_trivial_rows_apply(monkeypatch):
    _setup_url, repository, _ids = _corrections(monkeypatch)
    repository.refresh(observed_at=NOW)

    summaries = {row["album_key"]: row for row in repository.list_summaries()["items"]}
    assert summaries["rel-cedar"]["review_whole"] is False
    assert _rows(repository, "rel-cedar")[0][4:] == ("auto", "applied")


def test_album_details_show_corrected_values_beside_the_unchanged_tags(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    repository.refresh(observed_at=NOW)
    album = {"name": "Amber Cedar", "album_artist": "Amberline",
             "tracks": [{"disc_number": 1, "track_number": 1, "title": "don't wander", "artist": "Amberline"},
                        {"disc_number": 1, "track_number": 2, "title": "Song 2", "artist": "Amberline"}]}
    with isolatedPostgres._connect(setup_url) as connection:
        album_id = connection.execute("select id from library.local_albums where album_key = 'rel-cedar'").fetchone()["id"]
        apply_correction_display(connection, album, album_id=album_id)

    first, second = album["tracks"]
    assert (first["title"], first["display_title"]) == ("don't wander", "Don’t Wander")
    # A change waiting for approval is shown at once too; only its write waits.
    assert (second["artist"], second["display_artist"]) == ("Amberline", "Amberline & Guest Singer")
    assert "display_title" not in second, "no field when nothing differs"
    assert "display_title" not in album and "display_artist" not in album, "no field when nothing differs"


def test_a_waiting_change_is_shown_at_once_and_undo_clears_it(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    repository.refresh(observed_at=NOW)

    def shown():
        with isolatedPostgres._connect(setup_url) as connection:
            return connection.execute(
                "select artists.name as artist, tracks.corrected_artist from library.local_tracks tracks"
                " join library.local_artists artists on artists.id = tracks.artist_id"
                " where tracks.track_key = 'rel-cedar-2'").fetchone()

    assert (shown()["artist"], shown()["corrected_artist"]) == ("Amberline", "Amberline & Guest Singer")
    assert _rows(repository, "rel-cedar")[1][-1] == "pending", "shown, still waiting for approval"
    assert decide_album(service, "undo", "rel-cedar", "review") == 1
    assert shown()["corrected_artist"] is None
    assert _rows(repository, "rel-cedar")[0][-1] == "applied", "undoing the waiting change leaves the applied one"
    repository.refresh(observed_at=NOW)
    assert shown()["corrected_artist"] is None, "an undo is remembered after a refresh"


def test_a_skip_recorded_before_skip_was_removed_reads_as_undone(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    repository.refresh(observed_at=NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into library.local_album_musicbrainz_correction_decisions (library_id, album_key, field,"
            " disc_number, track_number, current_value, proposed_value, decision, decided_at)"
            " select library_id, album_key, field, disc_number, track_number, current_value, proposed_value,"
            " 'skipped', now() from library.local_album_musicbrainz_correction_rows"
            " where album_key = 'rel-cedar' and mode = 'review'")
        connection.execute("update library.local_tracks set title = 'song 2' where track_key = 'rel-cedar-2'")
    assert repository.refresh(observed_at=NOW) == 1

    assert {row[3]: row[-1] for row in _rows(repository, "rel-cedar")} == {"case": "applied", "track_artist_joined": "undone"}
    with isolatedPostgres._connect(setup_url) as connection:
        assert connection.execute("select corrected_artist from library.local_tracks"
                                  " where track_key = 'rel-cedar-2'").fetchone()["corrected_artist"] is None


def test_stored_counts_follow_tag_changes_and_an_album_that_loses_its_match(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    repository.refresh(observed_at=NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_tracks set title = 'Don''t Wander' where track_key = 'rel-cedar-1'")
        connection.execute("update library.local_album_musicbrainz_releases set state = 'release_group',"
                           " release_mbid = null, match_quality = null, track_order_differs = false"
                           " where album_key = 'rel-harbor'")

    repository.refresh(observed_at=NOW)

    assert {row["album_key"]: row["correction_count"] for row in repository.list_summaries()["items"]} == {"rel-cedar": 1}
    assert _rows(repository, "rel-harbor") == []


def test_an_album_whose_comparison_the_refresh_forgets_keeps_no_needed_count_and_is_notified_anew(monkeypatch):
    """The counts belong to the album (0769), not to its comparison: the refresh that prunes a comparison syncs them."""
    setup_url, repository = _waiting_and_automatic(monkeypatch)
    later, latest = NOW + timedelta(minutes=5), NOW + timedelta(minutes=9)
    needed = ("select album_key from library.local_album_musicbrainz_correction_groups"
              " where section = 'needed' order by album_key")
    repository.refresh(observed_at=NOW)
    assert repository.dismiss_matcher_notice(observed_at=NOW) is True
    with isolatedPostgres._connect(setup_url) as connection:
        assert [row["album_key"] for row in connection.execute(needed).fetchall()] == ["rel-harbor"]
        release = dict(connection.execute(
            "select state, release_mbid, match_quality, track_order_differs"
            " from library.local_album_musicbrainz_releases where album_key = 'rel-harbor'").fetchone())
        # The album loses its match: it is no longer compared.
        connection.execute("update library.local_album_musicbrainz_releases set state = 'release_group',"
                           " release_mbid = null, match_quality = null, track_order_differs = false"
                           " where album_key = 'rel-harbor'")

    repository.refresh(observed_at=later)

    with isolatedPostgres._connect(setup_url) as connection:
        assert connection.execute("select count(*) as n from library.local_album_musicbrainz_corrections"
                                  " where album_key = 'rel-harbor'").fetchone()["n"] == 0, "the comparison is pruned"
        assert [row["album_key"] for row in connection.execute(needed).fetchall()] == [], "and its count with it"
        # Matched again: it is new to the comparison, so its waiting change is notified.
        connection.execute("update library.local_album_musicbrainz_releases set state = %(state)s,"
                           " release_mbid = %(release_mbid)s, match_quality = %(match_quality)s,"
                           " track_order_differs = %(track_order_differs)s where album_key = 'rel-harbor'", release)
    assert repository.matcher_notice() is None

    repository.refresh(observed_at=latest)

    assert repository.matcher_notice() == {"raised_at": latest, "albums": 1}


def test_only_albums_with_a_change_waiting_for_approval_need_a_correction(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        # The artist credit is already in the tags: only the automatic case change is left.
        guest_id = connection.execute(
            "insert into library.local_artists (library_id, artist_key, name, metadata)"
            " select library_id, 'rel-amber-guest', 'Amberline & Guest Singer', '{}'::jsonb"
            " from library.local_tracks where track_key = 'rel-cedar-2' returning id").fetchone()["id"]
        connection.execute("update library.local_tracks set artist_id = %s where track_key = 'rel-cedar-2'",
                           (guest_id,))
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    repository.refresh(observed_at=NOW)

    assert _rows(repository, "rel-cedar") == [("title", "don't wander", "Don’t Wander", "case", "auto", "applied")]
    summaries = repository.list_summaries()
    assert [row["album_key"] for row in summaries["items"]] == ["rel-harbor"]
    assert summaries["total"] == 1
    assert repository.list_summaries(album_keys=["rel-cedar", "rel-harbor"])["items"][0]["album_key"] == "rel-harbor"
    assert len(repository.list_summaries(album_keys=["rel-cedar", "rel-harbor"])["items"]) == 1
    # Still listed as applied automatically, with Undo.
    assert "case" in {group["kind"] for group in service.edits_queue(section="applied")["kinds"]}


def test_opening_the_problematic_files_list_never_runs_the_comparison(monkeypatch):
    from types import SimpleNamespace

    from music_app.routes.musicbrainz_corrections_asgi import project_correction_problems_into_problematic_files

    setup_url, repository, _ids = _corrections(monkeypatch)
    repository.refresh(observed_at=NOW)
    statements = []

    class Recording:
        def __init__(self, connection):
            self._connection = connection

        def __enter__(self):
            self._inner = self._connection.__enter__()
            return self

        def __exit__(self, *args):
            return self._connection.__exit__(*args)

        def execute(self, sql, *args, **kwargs):
            statements.append(str(sql))
            return self._inner.execute(sql, *args, **kwargs)

    recording = MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url},
        connect=lambda _url: Recording(isolatedPostgres._connect(setup_url)))
    actor = SimpleNamespace(account_id=1, current_library_id=1,
                            library_relationships=(SimpleNamespace(library_id=1, is_primary_owner=True),))
    request = SimpleNamespace(state=SimpleNamespace(current_actor=actor), app=SimpleNamespace(state=SimpleNamespace(
        musicbrainz_correction_service=MusicBrainzCorrectionService(recording), config={})))
    payload = {"items": [{"key": "rel-cedar", "name": "Amber Cedar", "problem_reasons": []},
                         {"key": "rel-none", "name": "Nothing", "problem_reasons": []}], "count": 2}

    project_correction_problems_into_problematic_files(request, payload)

    assert [item["problem_reasons"] for item in payload["items"]] == [["Data Correction Needed"], []]
    assert (payload["count"], payload["musicbrainz_correction_album_count"]) == (2, 2)
    assert len(statements) == 2, "the listed albums' stored counts and the total; no comparison"
    assert not any("media" in sql for sql in statements)


def _search(setup_url, query):
    from music_app.services.library_browse_postgres import _search_preview_sql

    params = {"query_like": f"%{query}%", "query_latin_like": None, "category_count": 0, "visible_categories": [],
              "include_missing": True, "search_artist_keys": []}
    with isolatedPostgres._connect(setup_url) as connection:
        return {row["album_key"] for row in connection.execute(_search_preview_sql(), params).fetchall()}


def test_search_finds_an_applied_correction_and_after_undo_only_the_tag(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    changed = []
    repository._on_change = changed.append
    with isolatedPostgres._connect(setup_url) as connection:
        # Search lists only albums with files on disk.
        connection.execute("insert into library.local_track_files (track_id, private_path, metadata)"
                           " select id, 'C:/Music/' || track_key || '.flac', '{}'::jsonb from library.local_tracks")
        # A small edit (a typo) applies automatically.
        connection.execute("update library.local_tracks set title = 'Harvsting' where track_key = 'rel-cedar-1'")
        connection.execute("update integration.musicbrainz_releases set media = %s where mbid = %s", (json.dumps(
            [_medium(1, ("Harvesting", "Amberline"), ("Song 2", "Amberline"))]), RELEASE))
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    repository.refresh(observed_at=NOW)

    with isolatedPostgres._connect(setup_url) as connection:
        stored = connection.execute("select title, corrected_title from library.local_tracks"
                                    " where track_key = 'rel-cedar-1'").fetchone()
    assert (stored["title"], stored["corrected_title"]) == ("Harvsting", "Harvesting"), "the tag value stays"
    assert "rel-cedar" in _search(setup_url, "Harvesting") and "rel-cedar" in _search(setup_url, "Harvsting")
    assert changed and "rel-cedar" in changed[-1], "search, gallery and Problematic Files caches are invalidated"

    decide_album(service, "undo", "rel-cedar", "applied")

    with isolatedPostgres._connect(setup_url) as connection:
        assert connection.execute("select corrected_title from library.local_tracks"
                                  " where track_key = 'rel-cedar-1'").fetchone()["corrected_title"] is None
    assert "rel-cedar" not in _search(setup_url, "Harvesting")
    assert "rel-cedar" in _search(setup_url, "Harvsting")
    assert "rel-cedar" in changed[-1]


def test_an_albums_own_song_numbered_again_follows_the_last_track_on_a_row_naming_it(monkeypatch):
    # rel-cedar holds the release's two songs; its own song is tagged 1 again.
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        extra = connection.execute(
            "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
            " track_number, metadata) select library_id, album_id, artist_id, 'rel-cedar-extra', 'Night One', 1, 1,"
            " '{}'::jsonb from library.local_tracks where track_key = 'rel-cedar-1' returning id").fetchone()["id"]

    repository.refresh(observed_at=NOW)

    assert ("track_number", "1", "3", "disc_track_number", "auto", "applied") in _rows(repository, "rel-cedar")
    with isolatedPostgres._connect(setup_url) as connection:
        named = {(row["field"], row["local_track_id"]) for row in connection.execute(
            "select field, local_track_id from library.local_album_musicbrainz_correction_rows"
            " where album_key = 'rel-cedar' and track_number = 1").fetchall()}
    first = _track_id(setup_url, "rel-cedar-1")
    assert named == {("track_number", extra), ("title", first)}


def _shown_on_tracks(setup_url, *track_keys):
    with isolatedPostgres._connect(setup_url) as connection:
        return {row["track_key"]: (row["corrected_title"], row["corrected_artist"], row["corrected_track_number"])
                for row in connection.execute(
                    "select track_key, corrected_title, corrected_artist, corrected_track_number"
                    " from library.local_tracks where track_key = any(%s)", (list(track_keys),)).fetchall()}


def _listened(setup_url, track_id, **tags):
    from music_app.services.musicbrainz_correction_display import with_corrected_listen_names

    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_tracks where id = %s",
                                        (track_id,)).fetchone()["library_id"]
    return with_corrected_listen_names(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, {**tags, "canonical_match": {"library_track_id": str(track_id)}},
        library_id=library_id, connect=lambda _url: isolatedPostgres._connect(setup_url))


def test_two_songs_at_one_place_each_show_and_are_listened_to_by_the_changes_naming_them(monkeypatch):
    # rel-cedar's own song is tagged 1 beside the release's first song: the title row names the release's song,
    # the renumbering row the album's own. Each change shows on its own track only, in search, the gallery, album
    # details and listens; undone, the track goes back to its tags.
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        extra = connection.execute(
            "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
            " track_number, metadata) select library_id, album_id, artist_id, 'rel-cedar-extra', 'Night One', 1, 1,"
            " '{}'::jsonb from library.local_tracks where track_key = 'rel-cedar-1' returning id").fetchone()["id"]
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    repository.refresh(observed_at=NOW)

    assert _shown_on_tracks(setup_url, "rel-cedar-1", "rel-cedar-extra") == {
        "rel-cedar-1": ("Don’t Wander", None, None), "rel-cedar-extra": (None, None, 3)}
    with isolatedPostgres._connect(setup_url) as connection:
        album_id = connection.execute("select id from library.local_albums where album_key = 'rel-cedar'").fetchone()["id"]
        named = {(row["field"], row["track_key"]) for row in album_display_rows(connection, album_id=album_id)
                 if row["track_number"] == 1}
    assert named == {("title", "rel-cedar-1"), ("track_number", "rel-cedar-extra")}, "album details match by track"
    tags = {"title": "Night One", "artist": "Amberline", "album": "Amber Cedar", "album_artist": "Amberline",
            "track_number": "1"}
    assert _listened(setup_url, extra, **tags) == {**tags, "track_number": "3",
                                                   "canonical_match": {"library_track_id": str(extra)}}

    renumbered = {"album_key": "rel-cedar", "field": "track_number", "disc_number": 1, "track_number": 1,
                  "current_value": "1", "proposed_value": "3"}
    assert service.decide_rows(action="undo", section="applied", rows=[renumbered], actor_account_id=None) == 1
    assert _shown_on_tracks(setup_url, "rel-cedar-extra") == {"rel-cedar-extra": (None, None, None)}
    assert _listened(setup_url, extra, **tags)["track_number"] == "1", "undone: the tag number"


def test_a_waiting_track_number_change_is_listened_to_until_written_and_not_once_undone(monkeypatch):
    # A waiting renumbering counts as soon as it is queued, and once approved until it is written.
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        extra = connection.execute(
            "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
            " track_number, metadata) select library_id, album_id, artist_id, 'rel-cedar-extra', 'Night One', 1, 1,"
            " '{}'::jsonb from library.local_tracks where track_key = 'rel-cedar-1' returning id").fetchone()["id"]
    repository.refresh(observed_at=NOW)
    renumbered = {"album_key": "rel-cedar", "field": "track_number", "disc_number": 1, "track_number": 1,
                  "current_value": "1", "proposed_value": "3"}
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    service.decide_rows(action="undo", section="applied", rows=[renumbered], actor_account_id=None)
    with isolatedPostgres._connect(setup_url) as connection:
        # The same change, waiting for approval (as a less than perfect match proposes it).
        connection.execute("delete from library.local_album_musicbrainz_correction_decisions"
                           " where album_key = 'rel-cedar' and field = 'track_number'")
        connection.execute("update library.local_album_musicbrainz_correction_rows set mode = 'review'"
                           " where album_key = 'rel-cedar' and field = 'track_number'")
        repository._store_derived(connection, ["rel-cedar"])
    number = lambda: _listened(setup_url, extra, title="Night One", artist="Amberline", track_number="1")["track_number"]

    assert number() == "3", "queued"
    assert service.decide_rows(action="approve", section="review", rows=[renumbered], actor_account_id=None) == 1
    assert number() == "3", "approved, not yet written"
    assert service.decide_rows(action="undo", section="review", rows=[renumbered], actor_account_id=None) == 1
    assert number() == "1", "undone"


def _track_id(setup_url, track_key):
    with isolatedPostgres._connect(setup_url) as connection:
        return connection.execute("select id from library.local_tracks where track_key = %s",
                                  (track_key,)).fetchone()["id"]


def test_copies_of_a_song_at_one_position_never_fail_the_refresh_or_a_decision(monkeypatch):
    # One such album used to fail the whole refresh, which then stored nothing.
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        for key, title in (("same", "don't wander"), ("other-case", "DON'T WANDER")):
            connection.execute(
                "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
                " track_number, metadata) select library_id, album_id, artist_id, %s, %s, 1, 1, '{}'::jsonb"
                " from library.local_tracks where track_key = 'rel-cedar-1'", (f"rel-cedar-1-{key}", title))
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)

    assert repository.refresh(observed_at=NOW) == 2
    with isolatedPostgres._connect(setup_url) as connection:
        shown = connection.execute("select corrected_title from library.local_tracks"
                                   " where track_key like 'rel-cedar-1%%'", ()).fetchall()
    assert [row["corrected_title"] for row in shown] == ["Don’t Wander"] * 3
    assert decide_album(service, "undo", "rel-cedar", "applied") == 2, "one row per distinct tag value"


def test_a_song_found_on_another_edition_keeps_its_title_from_the_other_song_at_its_number(monkeypatch):
    from music_app.services.album_local_extras import write_album_leftovers

    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        added = [connection.execute(
            "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
            " track_number, metadata) select library_id, album_id, artist_id, %s, %s, 1, 3, '{}'::jsonb"
            " from library.local_tracks where track_key = 'rel-cedar-1' returning id, library_id",
            (f"rel-cedar-{title}", title)).fetchone() for title in ("night ferry", "Zinc Garden")]
        write_album_leftovers(connection, added[0]["library_id"], {"rel-cedar": [{
            "folder": "Amber Cedar/Bonus", "outcome": "other_edition", "track_ids": [added[0]["id"]],
            "release_mbid": BOX, "release_group_mbid": GROUP, "observed_at": NOW, "signals": ["track_list"],
            "edition_tracks": [{"track_id": added[0]["id"], "release_disc": 2, "release_position": 3,
                                "title": "Night Ferry"}]}]})
    repository.refresh(observed_at=NOW)

    rows = {(row["current_value"], row["proposed_value"]) for row in repository.album_rows(album_key="rel-cedar")
            if row["field"] == "title"}
    assert ("night ferry", "Night Ferry") in rows
    assert not any(current == "Zinc Garden" for current, _proposed in rows)


def test_new_comparison_rules_recompare_only_marked_albums(monkeypatch):
    # A rules bump changes every signature, yet only marked albums are compared again: nothing at
    # startup, on a request or from the watcher walks the library.
    from music_app.services import musicbrainz_corrections_postgres as store

    setup_url, repository, _ids = _corrections(monkeypatch)
    repository.refresh(observed_at=NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        before = connection.execute("select album_key, signature, computed_at"
                                    " from library.local_album_musicbrainz_corrections order by album_key").fetchall()
    monkeypatch.setattr(store, "_SIGNATURES_SQL", store._SIGNATURES_SQL.replace(
        f"'rules-{store.COMPARE_RULES_VERSION}'", f"'rules-{store.COMPARE_RULES_VERSION + 1}'"))

    assert repository.refresh(observed_at=NOW) == 0, "no album is marked"
    with isolatedPostgres._connect(setup_url) as connection:
        after = connection.execute("select album_key, signature, computed_at"
                                   " from library.local_album_musicbrainz_corrections order by album_key").fetchall()
        album_id = connection.execute("select id from library.local_albums where album_key = 'rel-cedar'").fetchone()["id"]
        connection.execute("insert into library.musicbrainz_correction_refresh_marks (album_id) values (%s)", (album_id,))
    assert after == before, "unmarked albums are untouched"
    assert repository.refresh(observed_at=NOW) == 1, "a marked album is compared under the new rules"


def test_the_matcher_kinds_and_disc_fields_can_be_stored(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    repository.refresh(observed_at=NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        for field, kind in (("artist", "leading_the"), ("album_artist", "placeholder"), ("title", "sequence_title"),
                            ("disc_number", "disc_split"), ("disc_total", "disc_split"),
                            ("track_number", "sequence_title"), ("disc_number", "bonus_disc")):
            connection.execute(
                "insert into library.local_album_musicbrainz_correction_rows (library_id, album_key, field,"
                " disc_number, track_number, current_value, proposed_value, kind, mode)"
                " select library_id, album_key, %s, 1, 2, '1', '2', %s, 'auto' from library.local_albums"
                " where album_key = 'rel-harbor'", (field, kind))
    album = {"name": "Harbor Field", "album_artist": "Amberline",
             "tracks": [{"disc_number": 1, "track_number": 2, "title": "Song 2", "artist": "Amberline"}]}
    with isolatedPostgres._connect(setup_url) as connection:
        album_id = connection.execute("select id from library.local_albums where album_key = 'rel-harbor'").fetchone()["id"]
        # Disc fields have no display field yet: they never break album details.
        apply_correction_display(connection, album, album_id=album_id)
    assert album["tracks"][0]["display_artist"] == "2"


def test_an_original_year_is_stored_shown_at_once_and_kept_beside_the_tag_year(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    repository.refresh(observed_at=NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into library.local_album_musicbrainz_correction_rows (library_id, album_key, field,"
            " disc_number, track_number, current_value, proposed_value, kind, mode)"
            " select library_id, album_key, 'year', 0, 0, '1994', '1977', 'original_year', 'auto'"
            " from library.local_albums where album_key = 'rel-harbor'")
        changed = repository._store_derived(connection, ["rel-harbor"])
        stored = connection.execute("select release_year, corrected_release_year from library.local_albums"
                                    " where album_key = 'rel-harbor'").fetchone()
        album_id = connection.execute("select id from library.local_albums where album_key = 'rel-harbor'").fetchone()["id"]
        album = {"name": "Harbor Field", "album_artist": "Amberline", "year": 1994, "display_year": "1994", "tracks": []}
        apply_correction_display(connection, album, album_id=album_id)

    assert changed == ("rel-harbor",), "a changed year publishes its album like any corrected value"
    assert stored["corrected_release_year"] == 1977 and stored["release_year"] != 1977, "the tag year is unchanged"
    assert (album["year"], album["display_year"]) == (1994, "1977")


def test_a_matcher_proposal_marks_its_album_and_the_refresh_stores_it(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    repository.refresh(observed_at=NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into library.local_album_musicbrainz_proposals (library_id, album_key, field, current_value,"
            " proposed_value, kind, observed_at)"
            " select library_id, album_key, 'year', '', '1977', 'original_year', %s from library.local_albums"
            " where album_key = 'rel-cedar'", (NOW,))

    assert repository.refresh(observed_at=NOW) == 1, "the proposal marked its album, and only it"

    assert ("year", "", "1977", "original_year", "auto", "applied") in _rows(repository, "rel-cedar")
    with isolatedPostgres._connect(setup_url) as connection:
        assert connection.execute("select corrected_release_year from library.local_albums"
                                  " where album_key = 'rel-cedar'").fetchone()["corrected_release_year"] == 1977
        connection.execute("delete from library.local_album_musicbrainz_proposals where album_key = 'rel-cedar'")
    assert repository.refresh(observed_at=NOW) == 1
    assert not [row for row in _rows(repository, "rel-cedar") if row[0] == "year"], "a withdrawn proposal goes"


def test_undo_and_redo_of_one_applied_field_of_an_album_leave_its_other_fields(monkeypatch):
    # The album's title, year and album artist apply together, and each is a row of its own: it is undone alone.
    setup_url, repository, _ids = _corrections(monkeypatch)
    repository.refresh(observed_at=NOW)
    stored = [("album", 0, "Lantern Sessions", "Harbour Lantern", "album_title", "auto"),
              ("year", 0, "1994", "1977", "original_year", "auto"),
              ("album_artist", 0, "Robin Example", "Sam Fixture", "album_artist_renamed", "review"),
              ("title", 1, "sail out", "Sail Out", "case", "auto")]
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.local_album_musicbrainz_correction_rows where album_key = 'rel-harbor'")
        for field, track, current, proposed, kind, mode in stored:
            connection.execute(
                "insert into library.local_album_musicbrainz_correction_rows (library_id, album_key, field,"
                " disc_number, track_number, current_value, proposed_value, kind, mode)"
                " select library_id, album_key, %s, %s, %s, %s, %s, %s, %s from library.local_albums"
                " where album_key = 'rel-harbor'", (field, 1 if track else 0, track, current, proposed, kind, mode))
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    year = {"album_key": "rel-harbor", "field": "year", "disc_number": 0, "track_number": 0,
            "current_value": "1994", "proposed_value": "1977"}

    states = lambda: {row["field"]: row["state"] for row in repository.album_rows(album_key="rel-harbor")}
    before = states()

    assert service.decide_rows(action="undo", section="applied", rows=[year], actor_account_id=None) == 1
    assert states() == {"album": "applied", "year": "undone", "album_artist": "pending", "title": "applied"}
    title = {**year, "field": "album", "current_value": "Lantern Sessions", "proposed_value": "Harbour Lantern"}
    assert service.decide_rows(action="undo", section="applied", rows=[title], actor_account_id=None) == 1

    assert service.decide_rows(action="redo", section="applied", rows=[year], actor_account_id=None) == 1
    assert states() == {**before, "album": "undone"}


def test_a_waiting_change_undone_beside_an_approved_one_of_its_album_stays_listed_before_it(monkeypatch):
    """Two waiting changes of one album and kind: one approved, then the other undone. The queue read anew lists
    both under the waiting changes, the undone one where it stood."""
    setup_url, repository, _ids = _corrections(monkeypatch)
    repository.refresh(observed_at=NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.local_album_musicbrainz_correction_rows where album_key = 'rel-harbor'")
        for track, current, proposed in ((1, "sail out", "Sailing Out"), (2, "come in", "Coming In")):
            connection.execute(
                "insert into library.local_album_musicbrainz_correction_rows (library_id, album_key, field,"
                " disc_number, track_number, current_value, proposed_value, kind, mode)"
                " select library_id, album_key, 'title', 1, %s, %s, %s, 'track_title', 'review' from library.local_albums"
                " where album_key = 'rel-harbor'", (track, current, proposed))
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    picked = lambda track, current, proposed: {
        "album_key": "rel-harbor", "field": "title", "disc_number": 1, "track_number": track,
        "current_value": current, "proposed_value": proposed}

    def listed():
        # Each kind's own page, as the queue reads it.
        return {section: [(row["track_number"], row["state"]) for kind in part["kinds"]
                          for album in service.edits_queue_page(section=section, kind=kind["kind"], after=None,
                                                                limit=50)["albums"]
                          if album["album_key"] == "rel-harbor" for row in album["rows"]]
                for section, part in service.edits_queue_sections()["sections"].items()}

    # Rows written directly: the first decision stores the album's groups.
    assert service.decide_rows(action="approve", section="review", actor_account_id=None,
                               rows=[picked(2, "come in", "Coming In")]) == 1
    assert service.decide_rows(action="undo", section="review", actor_account_id=None,
                               rows=[picked(1, "sail out", "Sailing Out")]) == 1

    assert listed() == {"review": [(1, "undone"), (2, "approved")], "applied": []}


def test_an_undo_and_a_redo_in_the_queue_are_each_told_in_log_history_and_an_approval_is_not(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    repository.refresh(observed_at=NOW)
    stored = [("year", 0, "1994", "1977", "original_year", "auto"),
              ("title", 1, "sail out", "Sail Out", "case", "auto"),
              ("album_artist", 0, "Robin Example", "Sam Fixture", "album_artist_renamed", "review")]
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.local_album_musicbrainz_correction_rows where album_key = 'rel-harbor'")
        for field, track, current, proposed, kind, mode in stored:
            connection.execute(
                "insert into library.local_album_musicbrainz_correction_rows (library_id, album_key, field,"
                " disc_number, track_number, current_value, proposed_value, kind, mode)"
                " select library_id, album_key, %s, %s, %s, %s, %s, %s, %s from library.local_albums"
                " where album_key = 'rel-harbor'", (field, 1 if track else 0, track, current, proposed, kind, mode))
        album = connection.execute(
            "select albums.title, artists.name from library.local_albums albums"
            " left join library.local_artists artists on artists.id = albums.artist_id"
            " where albums.album_key = 'rel-harbor'").fetchone()
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    picked = lambda field, track, current, proposed: {
        "album_key": "rel-harbor", "field": field, "disc_number": 1 if track else 0, "track_number": track,
        "current_value": current, "proposed_value": proposed}
    year, title = picked("year", 0, "1994", "1977"), picked("title", 1, "sail out", "Sail Out")

    def told():
        with isolatedPostgres._connect(setup_url) as connection:
            return [(row["payload"]["action"], row["payload"]["album"], row["payload"].get("artist") or None,
                     row["payload"]["message"], "undo_ref" in row["payload"])
                    for row in connection.execute(
                        "select payload from ops.log_history_events"
                        " where payload->>'source' = 'musicbrainz' order by revision").fetchall()]

    assert service.decide_rows(action="approve", section="review", actor_account_id=None,
                               rows=[picked("album_artist", 0, "Robin Example", "Sam Fixture")]) == 1
    assert told() == [], "an approval is no entry"

    # Two rows of one album undone by one press are one entry, with no Undo of its own.
    assert service.decide_rows(action="undo", section="applied", rows=[year, title], actor_account_id=None) == 2
    undone = ("MusicBrainz change undone", album["title"], album["name"],
              "Year: 1977 → 1994; Disc 1 track 1 title: Sail Out → sail out", False)
    assert told() == [undone], "an Undo goes from the new value back to the old one"

    assert service.decide_rows(action="redo", section="applied", rows=[year], actor_account_id=None) == 1
    assert told() == [undone, ("MusicBrainz change redone", album["title"], album["name"], "Year: 1994 → 1977", False)]

    # A press that decides nothing tells nothing.
    assert service.decide_rows(action="redo", section="applied", rows=[year], actor_account_id=None) == 0
    assert len(told()) == 2


def _own_fields(repository, album_key):
    return {row[0]: (row[4], row[5]) for row in _rows(repository, album_key) if row[0] in ("album", "year", "album_artist")}


def test_a_certain_match_applies_the_albums_title_and_year_together_and_undo_takes_one_alone(monkeypatch):
    # The whole path: the comparison stores the rows, the album shows them applied, Undo is offered on each.
    setup_url, repository, _ids = _corrections(monkeypatch, harbor_tier=None)
    with isolatedPostgres._connect(setup_url) as connection:
        _propose(connection, "rel-harbor", "year", "1994", "1977", "original_year")
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    repository.refresh(observed_at=NOW)

    assert _own_fields(repository, "rel-harbor") == {"album": ("auto", "applied"), "year": ("auto", "applied")}
    assert "rel-harbor" not in [item["album_key"] for item in repository.list_summaries()["items"]], "nothing waits"

    year = {"album_key": "rel-harbor", "field": "year", "disc_number": 0, "track_number": 0,
            "current_value": "1994", "proposed_value": "1977"}
    # The queue says which changes apply on their own: Redo of one updates its row and reads the queue no more.
    kinds = [group["kind"] for group in service.edits_queue(section="applied")["kinds"]]
    listed = {row["field"]: row["mode"] for kind in kinds
              for album in service.edits_queue_page(section="applied", kind=kind, after=None, limit=50)["albums"]
              if album["album_key"] == "rel-harbor" for row in album["rows"]}
    assert (listed["album"], listed["year"]) == ("auto", "auto")

    assert service.decide_rows(action="undo", section="applied", rows=[year], actor_account_id=None) == 1
    assert _own_fields(repository, "rel-harbor") == {"album": ("auto", "applied"), "year": ("auto", "undone")}


def test_undo_of_the_album_artist_on_a_certain_match_leaves_the_title_and_the_year(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch, harbor_tier=None)
    with isolatedPostgres._connect(setup_url) as connection:
        _propose(connection, "rel-harbor", "year", "1994", "1977", "original_year")
        # The release credits another spelling of the album's artist.
        connection.execute("update integration.musicbrainz_releases set artist_credit = %s where mbid = %s",
                           (json.dumps(_credit("Amberline Trio")), BOX))
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    repository.refresh(observed_at=NOW)

    applied = {"album": ("auto", "applied"), "year": ("auto", "applied"), "album_artist": ("auto", "applied")}
    assert _own_fields(repository, "rel-harbor") == applied

    current, proposed = next(row[1:3] for row in _rows(repository, "rel-harbor") if row[0] == "album_artist")
    assert proposed == "Amberline Trio"
    artist = {"album_key": "rel-harbor", "field": "album_artist", "disc_number": 0, "track_number": 0,
              "current_value": current, "proposed_value": proposed}
    assert service.decide_rows(action="undo", section="applied", rows=[artist], actor_account_id=None) == 1
    assert _own_fields(repository, "rel-harbor") == {**applied, "album_artist": ("auto", "undone")}

    # The next comparison keeps it undone, and the other two applied.
    repository.refresh(observed_at=NOW + timedelta(minutes=1))
    assert _own_fields(repository, "rel-harbor") == {**applied, "album_artist": ("auto", "undone")}


def test_a_match_the_matcher_holds_back_on_applies_no_album_field_and_still_fixes_a_songs_title(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _propose(connection, "rel-harbor", "year", "1994", "1977", "original_year")
        connection.execute("update library.local_tracks set title = 'song 1' where track_key = 'rel-harbor-1'")
    repository.refresh(observed_at=NOW)

    assert _own_fields(repository, "rel-harbor") == {"album": ("review", "pending"), "year": ("review", "pending")}
    assert ("title", "song 1", "Song 1", "case", "auto", "applied") in _rows(repository, "rel-harbor")


def _propose(connection, album_key, field, current, proposed, kind, track=0):
    connection.execute(
        "insert into library.local_album_musicbrainz_proposals (library_id, album_key, field, disc_number,"
        " track_number, current_value, proposed_value, kind, observed_at)"
        " select library_id, album_key, %s, %s, %s, %s, %s, %s, %s from library.local_albums where album_key = %s",
        (field, 1 if track else 0, track, current, proposed, kind, NOW, album_key))


def test_the_track_order_is_one_proposal_for_the_album_decided_from_any_of_its_rows(monkeypatch):
    # A moved order applies automatically (no edition has the album's own order), and undoing any of its rows
    # undoes the album's whole order, never its other changes. Rows name the song (T1).
    _setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(_setup_url) as connection:
        _propose(connection, "rel-cedar", "track_number", "1", "2", "track_order", track=1)
        _propose(connection, "rel-cedar", "track_number", "2", "1", "track_order", track=2)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    repository.refresh(observed_at=NOW)

    order = [row for row in repository.album_rows(album_key="rel-cedar") if row["kind"] == "track_order"]
    assert [(row["track_number"], row["proposed_value"], row["mode"], row["state"]) for row in order] == [
        (1, "2", "auto", "applied"), (2, "1", "auto", "applied")]
    labels = {row["track_number"]: row["label"] for row in service.get_correction(album_key="rel-cedar")["corrections"]
              if row["kind"] == "track_order"}
    with isolatedPostgres._connect(_setup_url) as connection:
        titles = {row["track_number"]: row["title"] for row in connection.execute(
            "select track_number, title from library.local_tracks where track_key like 'rel-cedar-%'").fetchall()}
    assert labels == titles
    one = {key: order[1][key] for key in ("field", "disc_number", "track_number", "current_value", "proposed_value")}

    assert service.decide_rows(action="undo", section="applied", rows=[{**one, "album_key": "rel-cedar"}],
                               actor_account_id=None) == 2
    states = {(row["kind"], row["track_number"]): row["state"] for row in repository.album_rows(album_key="rel-cedar")}
    assert states[("track_order", 1)] == states[("track_order", 2)] == "undone", "undone as one"
    assert states[("track_artist_joined", 2)] == "pending", "the album's other changes stay as they were"


def test_a_page_of_track_orders_holds_each_album_s_every_move_and_one_move_decides_them_all(monkeypatch):
    # The Edits Queue shows an album's order as one row: a page is cut between albums, never inside one, so
    # the row always holds every move; and a decision named by any move decides all of them.
    _setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(_setup_url) as connection:
        for album_key, count in (("rel-cedar", 3), ("rel-harbor", 2)):
            for track in range(1, count + 1):
                _propose(connection, album_key, "track_number", str(track), str(track % count + 1), "track_order",
                         track=track)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    repository.refresh(observed_at=NOW)

    first = _kind_page(repository, section="applied", kind="track_order", after=None, limit=1)
    second = _kind_page(repository, section="applied", kind="track_order",
                        after=(first[0]["sort_title"], first[0]["album_key"]), limit=1)
    moves = {page[0]["album_key"]: [(row["track_number"], row["proposed_value"]) for row in page[0]["rows"]]
             for page in (first, second)}
    assert moves == {"rel-cedar": [(1, "2"), (2, "3"), (3, "1")], "rel-harbor": [(1, "2"), (2, "1")]}
    assert _kind_page(repository, section="applied", kind="track_order",
                      after=(second[0]["sort_title"], second[0]["album_key"]), limit=1) == []

    last = {key: first[0]["rows"][-1][key] for key in ("field", "disc_number", "track_number", "current_value",
                                                        "proposed_value")}
    assert service.decide_rows(action="undo", section="applied",
                               rows=[{**last, "album_key": first[0]["album_key"]}], actor_account_id=None) == len(
        first[0]["rows"])
    states = {key: {row["state"] for row in repository.album_rows(album_key=key) if row["kind"] == "track_order"}
              for key in moves}
    assert states == {key: {"undone" if key == first[0]["album_key"] else "applied"} for key in moves}



def test_a_page_read_through_an_album_says_whether_it_reached_that_album(monkeypatch):
    # The Edits Queue opened at a row reads the row's kind a page at a time only until the page holding its
    # album: each page read through an album says whether it got there, and an album not listed in the kind is
    # reached at once, so no read goes past where it would be.
    _setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(_setup_url) as connection:
        for album_key in ("rel-cedar", "rel-harbor"):
            _propose(connection, album_key, "track_number", "1", "2", "track_order", track=1)
            _propose(connection, album_key, "track_number", "2", "1", "track_order", track=2)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    repository.refresh(observed_at=NOW)
    first, second = [album["album_key"] for album in _kind_page(repository, section="applied", kind="track_order",
                                                                    after=None, limit=5)]

    def page(through, limit=1):
        return service.edits_queue_page(section="applied", kind="track_order", after=None, limit=limit,
                                        through=through)

    short = page(second)
    assert [album["album_key"] for album in short["albums"]] == [first] and short["more"] is True
    assert short["reached"] is False, "the album sorts after this page"
    assert page(first)["reached"] is True, "the page holds the album"
    assert page(second, limit=2)["reached"] is True
    assert page("rel-gone")["reached"] is True, "an album not listed in the kind is never read towards"
    assert page("rel-else")["reached"] is True


def _kind_page(repository, *, section, kind, after, limit):
    """One kind's albums of one page, not capped by rows."""
    return repository.kind_pages(section=section, kinds=[kind], after=after, limit=limit, rows=10_000)[kind]["albums"]


def test_an_extra_track_s_move_reads_as_extra_in_the_album_s_order_row(monkeypatch):
    # The album's own tracks the edition lacks show as extras in the proposed order.
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _propose(connection, "rel-cedar", "track_number", "1", "2", "track_order", track=1)
        _propose(connection, "rel-cedar", "track_number", "2", "3", "track_order", track=2)
        connection.execute("update library.local_album_musicbrainz_proposals set extra = true"
                           " where album_key = 'rel-cedar' and track_number = 2")
    repository.refresh(observed_at=NOW)

    (page,) = _kind_page(repository, section="applied", kind="track_order", after=None, limit=5)
    assert [(row["track_number"], row["extra"]) for row in page["rows"]] == [(1, False), (2, True)]
    assert {row["track_number"]: row["extra"] for row in repository.album_rows(album_key="rel-cedar")
            if row["kind"] == "track_order"} == {1: False, 2: True}

def test_a_release_group_match_gets_its_original_year_and_nothing_else(monkeypatch):
    # The original year depends on the release group alone; every other field needs the release. It applies
    # by itself: the group is known, whichever of its releases the album is.
    setup_url, repository, _ids = _corrections(monkeypatch)
    repository.refresh(observed_at=NOW)
    assert _rows(repository, "rel-else") == []
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_albums set release_year = 1994 where album_key = 'rel-else'")
        _propose(connection, "rel-else", "year", "1994", "1977", "original_year")
        _propose(connection, "rel-else", "title", "Track 01", "Opening", "sequence_title", track=1)

    repository.refresh(observed_at=NOW)

    assert _rows(repository, "rel-else") == [("year", "1994", "1977", "original_year", "auto", "applied")]
    with isolatedPostgres._connect(setup_url) as connection:
        assert connection.execute("select corrected_release_year from library.local_albums"
                                  " where album_key = 'rel-else'").fetchone()["corrected_release_year"] == 1977


def test_a_release_group_year_row_goes_once_the_tag_year_matches(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_albums set release_year = 1994 where album_key = 'rel-else'")
        _propose(connection, "rel-else", "year", "1994", "1977", "original_year")
    repository.refresh(observed_at=NOW)
    assert _rows(repository, "rel-else") != []
    with isolatedPostgres._connect(setup_url) as connection:
        # The tags now carry the original year; the matcher's next pass withdraws its proposal.
        connection.execute("update library.local_albums set release_year = 1977 where album_key = 'rel-else'")
        connection.execute("delete from library.local_album_musicbrainz_proposals where album_key = 'rel-else'")

    repository.refresh(observed_at=NOW)

    assert _rows(repository, "rel-else") == []
    with isolatedPostgres._connect(setup_url) as connection:
        assert connection.execute("select corrected_release_year from library.local_albums"
                                  " where album_key = 'rel-else'").fetchone()["corrected_release_year"] is None
        assert connection.execute("select count(*) as n from library.local_album_musicbrainz_corrections"
                                  " where album_key = 'rel-else'").fetchone()["n"] == 0


def test_an_album_that_loses_its_proposal_in_a_batch_where_another_changed_drops_its_shown_value(monkeypatch):
    # One refresh batch: rel-else (a release group match) loses its year proposal, so no comparison returns it,
    # while rel-cedar's signature changes. rel-else's shown year must go all the same.
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_albums set release_year = 1994 where album_key = 'rel-else'")
        _propose(connection, "rel-else", "year", "1994", "1977", "original_year")
    repository.refresh(observed_at=NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        assert connection.execute("select corrected_release_year from library.local_albums"
                                  " where album_key = 'rel-else'").fetchone()["corrected_release_year"] == 1977
        connection.execute("delete from library.local_album_musicbrainz_proposals where album_key = 'rel-else'")
        connection.execute("update library.local_tracks set title = 'song 2' where track_key = 'rel-cedar-2'")

    assert repository.refresh(observed_at=NOW) >= 1, "rel-cedar was compared again in the same batch"

    with isolatedPostgres._connect(setup_url) as connection:
        assert connection.execute("select corrected_release_year from library.local_albums"
                                  " where album_key = 'rel-else'").fetchone()["corrected_release_year"] is None


def test_0394_marks_an_album_showing_a_value_no_row_backs_and_the_refresh_clears_it(monkeypatch):
    # The value an earlier refresh left behind: rel-else shows a year with no stored row; rel-cedar's shown title
    # is backed by its own row and stays.
    from pathlib import Path

    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_tracks set title = 'don''t wander' where track_key = 'rel-cedar-1'")
    repository.refresh(observed_at=NOW)
    migration = (Path(__file__).resolve().parents[2] / "migrations" / "postgres"
                 / "0394_mark_musicbrainz_corrected_values_without_rows.sql").read_text(encoding="utf-8")
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_albums set corrected_release_year = 1983 where album_key = 'rel-else'")
        shown = connection.execute("select corrected_title from library.local_tracks"
                                   " where track_key = 'rel-cedar-1'").fetchone()["corrected_title"]
        assert shown, "rel-cedar-1 shows its corrected title"
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute(migration)
        marked = {row["album_key"] for row in connection.execute(
            "select albums.album_key from library.musicbrainz_correction_refresh_marks marks"
            " join library.local_albums albums on albums.id = marks.album_id").fetchall()}
    assert marked == {"rel-else"}, "only the album whose shown value no row backs"

    repository.refresh(observed_at=NOW)

    with isolatedPostgres._connect(setup_url) as connection:
        assert connection.execute("select corrected_release_year from library.local_albums"
                                  " where album_key = 'rel-else'").fetchone()["corrected_release_year"] is None
        assert connection.execute("select corrected_title from library.local_tracks"
                                  " where track_key = 'rel-cedar-1'").fetchone()["corrected_title"] == shown


def test_a_main_name_row_stored_before_the_credited_name_rule_is_dropped_on_the_next_refresh(monkeypatch):
    # An album keeps its credited name, although its artist's main name is another. Invented names.
    from music_app.services import musicbrainz_corrections_postgres as store

    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_artists set name = 'Fixture Duo' where artist_key = 'rel-amber'")
        connection.execute("update integration.musicbrainz_releases set artist_credit = %s", (json.dumps(
            [{"name": "Fixture Duo", "artist_name": "Fixture Folk Band", "join_phrase": ""}]),))
    repository.refresh(observed_at=NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        album_id = connection.execute("select id from library.local_albums where album_key = 'rel-cedar'").fetchone()["id"]
        # As code from before the rule stored it: the same tags and release, so the same signature without the rules.
        before_rule = connection.execute(
            store._SIGNATURES_SQL.replace(f"'rules-{store.COMPARE_RULES_VERSION}', ", ""),
            {"album_ids": [album_id]}).fetchone()["signature"]
        connection.execute(
            "insert into library.local_album_musicbrainz_correction_rows (library_id, album_key, field, current_value,"
            " proposed_value, kind, mode) select library_id, album_key, 'album_artist', 'Fixture Duo', 'Fixture Folk Band',"
            " 'album_artist_renamed', 'review' from library.local_albums where id = %s", (album_id,))
        connection.execute("update library.local_album_musicbrainz_corrections set signature = %s"
                           " where album_key = 'rel-cedar'", (before_rule,))
        connection.execute("insert into library.musicbrainz_correction_refresh_marks (album_id) values (%s)", (album_id,))

    repository.refresh(observed_at=NOW)

    assert "album_artist" not in {row[0] for row in _rows(repository, "rel-cedar")}


def test_0286_marks_and_the_refresh_withdraw_what_rules_4_no_longer_propose_and_keep_what_was_approved(monkeypatch):
    # Stored under rules 3: a later original year applied automatically, and a special purpose title the
    # owner approved. After 0286 and one refresh, the automatic year is withdrawn and the tag shows again;
    # the approved title stays. Invented names.
    from pathlib import Path

    from music_app.services import musicbrainz_correction_kinds as kinds
    from music_app.services import musicbrainz_corrections_postgres as store

    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_albums set release_year = 1969 where album_key = 'rel-else'")
        _propose(connection, "rel-else", "year", "1969", "1983", "original_year")
        connection.execute("update library.local_tracks set title = 'Untitled' where track_key = 'rel-cedar-1'")
        connection.execute("update integration.musicbrainz_releases set media = %s where mbid = %s", (json.dumps(
            [_medium(1, ("[untitled]", "Amberline"), ("Song 2", "Amberline", "Guest Singer"))]), RELEASE))
    with monkeypatch.context() as old_rules:
        old_rules.setattr(kinds, "is_proposable", lambda *_args: True)
        # Rules 3 withheld nothing: a wrapper-only title was proposed whatever the release group held.
        old_rules.setattr(kinds, "_withheld", lambda *_args: False)
        repository.refresh(observed_at=NOW)
    assert ("year", "1969", "1983", "original_year", "auto", "applied") in _rows(repository, "rel-else")
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into library.local_album_musicbrainz_correction_decisions (library_id, album_key, field, disc_number,"
            " track_number, current_value, proposed_value, decision, decided_at) select library_id, album_key, 'title',"
            " 1, 1, 'Untitled', '[untitled]', 'approved', %s from library.local_albums where album_key = 'rel-cedar'", (NOW,))
        album_ids = [row["id"] for row in connection.execute(
            "select id from library.local_albums where album_key in ('rel-else', 'rel-cedar')").fetchall()]
        old_signatures = store._SIGNATURES_SQL.replace(f"'rules-{store.COMPARE_RULES_VERSION}'", "'rules-3'")
        for signed in connection.execute(old_signatures, {"album_ids": album_ids}).fetchall():
            connection.execute("update library.local_album_musicbrainz_corrections corrections set signature = %s"
                               " from library.local_albums albums where albums.id = %s"
                               " and corrections.library_id = albums.library_id and corrections.album_key = albums.album_key",
                               (signed["signature"], signed["album_id"]))
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute((Path(__file__).resolve().parents[2] / "migrations" / "postgres"
                            / "0286_mark_musicbrainz_corrections_for_proposable_values.sql").read_text(encoding="utf-8"))
        marked = {row["album_key"] for row in connection.execute(
            "select albums.album_key from library.musicbrainz_correction_refresh_marks marks"
            " join library.local_albums albums on albums.id = marks.album_id").fetchall()}
    assert marked == {"rel-else", "rel-cedar"}, "only albums holding a value rules 4 no longer propose"

    assert repository.refresh(observed_at=NOW) == 2

    assert _rows(repository, "rel-else") == [], "the automatic later year is withdrawn"
    assert ("title", "Untitled", "[untitled]", "placeholder", "auto", "applied") in _rows(repository, "rel-cedar")
    with isolatedPostgres._connect(setup_url) as connection:
        years = connection.execute("select release_year, corrected_release_year from library.local_albums"
                                   " where album_key = 'rel-else'").fetchone()
        title = connection.execute("select corrected_title from library.local_tracks"
                                   " where track_key = 'rel-cedar-1'").fetchone()["corrected_title"]
    assert (years["release_year"], years["corrected_release_year"]) == (1969, None), "the tag year shows again"
    assert title == "[untitled]", "an approved change stays shown"



def test_a_credit_repeating_its_artist_is_read_once_flagged_for_a_remote_update_and_unflagged_once_fixed(monkeypatch):
    # The release and its tracks credit one artist twice, joined by " > ": MusicBrainz's data error.
    # Nothing is proposed from it, and 0413 marks the album to be compared again.
    from pathlib import Path

    setup_url, repository, _ids = _corrections(monkeypatch)
    artist = "00000000-0000-4000-8000-0000000000d1"
    once = [{"name": "Amberline", "artist_mbid": artist, "artist_name": "Amberline", "join_phrase": ""}]
    twice = [{**once[0], "join_phrase": " > "}, once[0]]

    def credit_release(credit):
        # As a release lookup stores it: a new answer is a new refresh time.
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute(
                "update integration.musicbrainz_releases set artist_credit = %s, media = %s,"
                " refreshed_at = refreshed_at + interval '1 minute' where mbid = %s",
                (json.dumps(credit), json.dumps([{"position": 1, "tracks": [
                    {"position": 1, "title": "Don’t Wander", "artist_credit": credit},
                    {"position": 2, "title": "Song 2", "artist_credit": credit}]}]), RELEASE))

    def flags():
        with isolatedPostgres._connect(setup_url) as connection:
            return [tuple(row.values()) for row in connection.execute(
                "select album_key, source, reason from library.musicbrainz_contribution_flags"
                " where target_kind = 'album' order by album_key").fetchall()]

    credit_release(twice)
    repository.refresh(observed_at=NOW)

    assert {row[0] for row in _rows(repository, "rel-cedar")} == {"title"}
    assert flags() == [("rel-cedar", "automatic", "credit_repeats_artist")]

    migration = Path("migrations/postgres/0413_flag_musicbrainz_credits_repeating_an_artist.sql").read_text(encoding="utf-8")
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute(migration[migration.index("insert into library.musicbrainz_correction_refresh_marks"):])
        assert [row["album_key"] for row in connection.execute(
            "select albums.album_key from library.musicbrainz_correction_refresh_marks marks"
            " join library.local_albums albums on albums.id = marks.album_id").fetchall()] == ["rel-cedar"]

    credit_release(once)
    repository.refresh(observed_at=NOW)

    assert flags() == []


def test_a_suite_numbered_bare_flags_its_album_beside_mbid_infos_own_reason(monkeypatch):
    # -- needs Tag warnings' 0415: one flag row per (album, source, reason).
    # MusicBrainz should name a suite's parts "Part 1", not "(1)".
    setup_url, repository, _ids = _corrections(monkeypatch)
    suite = [_medium(1, ("Suite (1)", "Amberline"), ("Suite (2)", "Amberline"))]

    def flags():
        with isolatedPostgres._connect(setup_url) as connection:
            return [tuple(row.values()) for row in connection.execute(
                "select album_key, reason from library.musicbrainz_contribution_flags where target_kind = 'album'"
                " order by album_key, reason").fetchall()]

    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update integration.musicbrainz_releases set media = %s,"
                           " refreshed_at = refreshed_at + interval '1 minute' where mbid = %s",
                           (json.dumps(suite), RELEASE))
    repository.refresh(observed_at=NOW)
    assert flags() == [("rel-cedar", "part_number_style")]

    # MBID Info's reason is its own row: the comparison adds and clears only its own reasons beside it.
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("insert into library.musicbrainz_contribution_flags (library_id, target_kind, album_key, source,"
                           " reason, created_at, updated_at) select library_id, 'album', album_key, 'automatic',"
                           " 'musicbrainz_tracklist_malformed', now(), now() from library.musicbrainz_contribution_flags")
        connection.execute("update integration.musicbrainz_releases set title = 'Amber Cedar Suite',"
                           " refreshed_at = refreshed_at + interval '2 minutes' where mbid = %s", (RELEASE,))
    repository.refresh(observed_at=NOW)
    assert flags() == [("rel-cedar", "musicbrainz_tracklist_malformed"), ("rel-cedar", "part_number_style")]
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update integration.musicbrainz_releases set media = %s,"
                           " refreshed_at = refreshed_at + interval '3 minutes' where mbid = %s",
                           (json.dumps([_medium(1, ("Suite Part 1", "Amberline"), ("Suite Part 2", "Amberline"))]), RELEASE))
    repository.refresh(observed_at=NOW)
    assert flags() == [("rel-cedar", "musicbrainz_tracklist_malformed")]


def test_a_suites_parts_numbered_bare_in_the_tags_are_stored_as_named_parts(monkeypatch):
    # "Suite (1)" is proposed as "Suite, Part 1", kind part_number.
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_tracks set title = 'Suite (' || track_number || ')'"
                           " where album_id = (select id from library.local_albums where album_key = 'rel-cedar')")
        connection.execute("update integration.musicbrainz_releases set media = %s,"
                           " refreshed_at = refreshed_at + interval '1 minute' where mbid = %s",
                           (json.dumps([_medium(1, ("Suite (1)", "Amberline"), ("Suite (2)", "Amberline"))]), RELEASE))
    repository.refresh(observed_at=NOW)

    assert {row for row in _rows(repository, "rel-cedar") if row[0] == "title"} == {
        ("title", "Suite (1)", "Suite, Part 1", "part_number", "review", "pending"),
        ("title", "Suite (2)", "Suite, Part 2", "part_number", "review", "pending")}


def test_a_flat_album_of_a_two_disc_release_stores_disc_numbers_track_numbers_and_disc_names(monkeypatch):
    # CD names, CD2 renumbered from 1, applied automatically; a written disc name is compared again.
    setup_url, repository, _ids = _corrections(monkeypatch)
    media = [{**_medium(1, ("Don't Wander", "Amberline")), "title": "Verse"},
             {**_medium(2, ("Song 2", "Amberline")), "title": "Chorus"}]
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update integration.musicbrainz_releases set media = %s,"
                           " refreshed_at = refreshed_at + interval '1 minute' where mbid = %s", (json.dumps(media), RELEASE))
        connection.execute("update library.local_album_musicbrainz_releases set match_quality = 'reordered',"
                           " track_order_differs = true, track_pairing = %s where album_key = 'rel-cedar'",
                           (json.dumps([{"disc_number": 1, "track_number": 1, "release_disc": 1, "release_position": 1},
                                       {"disc_number": 1, "track_number": 2, "release_disc": 2, "release_position": 1}]),))
    repository.refresh(observed_at=NOW)
    disc_rows = lambda: {row for row in _rows(repository, "rel-cedar") if row[0].startswith(("disc", "track_number"))}
    assert disc_rows() == {
        ("disc_subtitle", "", "Verse", "disc_split", "auto", "applied"), ("disc_subtitle", "", "Chorus", "disc_split", "auto", "applied"),
        ("disc_number", "1", "2", "disc_split", "auto", "applied"),
        ("track_number", "2", "1", "disc_track_number", "auto", "applied")}

    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_tracks set metadata = coalesce(metadata, '{}'::jsonb)"
                           " || '{\"disc_subtitle\": \"Verse\"}' where track_key = 'rel-cedar-1'")
    repository.refresh(observed_at=NOW)
    assert ("disc_subtitle", "", "Verse", "disc_split", "auto", "applied") not in disc_rows()


def test_files_the_stored_pairing_merges_into_one_release_track_are_named_as_its_parts(monkeypatch):
    # The release holds rel-cedar's two files as one track; the stored pairing names each file.
    setup_url, repository, _ids = _corrections(monkeypatch)
    first, second = _track_id(setup_url, "rel-cedar-1"), _track_id(setup_url, "rel-cedar-2")
    merged = {"release_disc": 1, "release_position": 1, "joined": "merged", "length_delta_s": -7.0}
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update integration.musicbrainz_releases set media = %s,"
                           " refreshed_at = refreshed_at + interval '1 minute' where mbid = %s",
                           (json.dumps([_medium(1, ("The Crown", "Amberline"))]), RELEASE))
        for key, title in (("rel-cedar-1", "Opening"), ("rel-cedar-2", "Finale")):
            connection.execute("update library.local_tracks set title = %s where track_key = %s", (title, key))
        connection.execute("update library.local_album_musicbrainz_releases set track_pairing = %s"
                           " where album_key = 'rel-cedar'",
                           (json.dumps([{"disc_number": 1, "track_number": 1, "local_track_id": first, **merged},
                                        {"disc_number": 1, "track_number": 2, "local_track_id": second, **merged}]),))
    repository.refresh(observed_at=NOW)

    assert {row for row in _rows(repository, "rel-cedar") if row[0] == "title"} == {
        ("title", "Opening", "The Crown I: Opening", "suite_part", "auto", "applied"),
        ("title", "Finale", "The Crown II: Finale", "suite_part", "auto", "applied")}


def test_a_confirmed_artist_rename_waits_on_each_album_its_decision_lists_decided_or_not(monkeypatch):
    # rel-harbor is the artist's album the decision leaves off (say, already under another artist of that name).
    setup_url, repository, ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        album = connection.execute(
            "insert into library.local_albums (library_id, artist_id, album_key, title, metadata)"
            " select library_id, %s, 'rel-ember', 'Ember', '{}'::jsonb from library.local_artists where id = %s"
            " returning id", (ids["amber"], ids["amber"])).fetchone()["id"]
        connection.execute(
            "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
            " track_number, metadata) select library_id, %s, %s, 'rel-ember-1', 'Glow', 1, 1, '{}'::jsonb"
            " from library.local_albums where id = %s", (album, ids["amber"], album))
    repository.refresh(observed_at=NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into library.local_artist_musicbrainz_renames (library_id, local_artist_id, local_name,"
            " credit_name, artist_mbid, confirmed_by_album_key, matcher_version, observed_at)"
            " select library_id, id, name, 'Amberline Collective', %s, 'rel-cedar', 5, %s"
            " from library.local_artists where id = %s", (AMBER, NOW, ids["amber"]))
        connection.execute(
            "insert into library.local_album_musicbrainz_artist_renames (library_id, album_key, local_artist_id)"
            " select library_id, key, id from library.local_artists, unnest(array['rel-cedar', 'rel-ember']) key"
            " where id = %s", (ids["amber"],))
    repository.refresh(observed_at=NOW)

    # Its album artist and each of its tracks still under the old name, in one rename.
    renamed = ("album_artist", "Amberline", "Amberline Collective", "artist_rename", "review", "pending")
    track = ("artist", "Amberline", "Amberline Collective", "artist_rename", "review", "pending")
    with isolatedPostgres._connect(setup_url) as connection:
        under_old_name = {row["album_key"]: row["count"] for row in connection.execute(
            "select albums.album_key, count(*) as count from library.local_tracks tracks"
            " join library.local_albums albums on albums.id = tracks.album_id"
            " where albums.album_key in ('rel-cedar', 'rel-ember') and tracks.artist_id = %s"
            " group by albums.album_key", (ids["amber"],)).fetchall()}
    for key in ("rel-cedar", "rel-ember"):
        assert under_old_name[key] >= 1, key
        assert [row for row in _rows(repository, key) if row[0] in ("album_artist", "artist")] == [
            renamed, *[track] * under_old_name[key]], key
    for key in ("rel-harbor", "rel-else"):
        assert [row for row in _rows(repository, key) if row[3] == "artist_rename"] == [], key

    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.local_artist_musicbrainz_renames")
    repository.refresh(observed_at=NOW)
    for key in ("rel-cedar", "rel-ember"):
        assert [row for row in _rows(repository, key) if row[3] == "artist_rename"] == [], key


def test_an_approved_artist_rename_shows_and_is_listened_to_on_each_track_still_under_the_old_name(monkeypatch):
    # The album's match is certain, so the rename shows already while it waits, and the same once approved, as the writer
    # renames them: a track whose artist is the old name in
    # any case follows the rename; a guest's track keeps its own artist. Once the rename is gone, every track goes back to its tags.
    setup_url, repository, ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        for key, name in (("amberline-lower", "amberline"), ("guest-singer", "Guest Singer")):
            artist = connection.execute(
                "insert into library.local_artists (library_id, artist_key, name, metadata)"
                " select library_id, %s, %s, '{}'::jsonb from library.local_artists where id = %s returning id",
                (key, name, ids["amber"])).fetchone()["id"]
            connection.execute(
                "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
                " track_number, metadata) select library_id, album_id, %s, %s, 'Coda', 1, 9, '{}'::jsonb"
                " from library.local_tracks where track_key = 'rel-cedar-1'", (artist, f"rel-cedar-{key}"))
        connection.execute(
            "insert into library.local_artist_musicbrainz_renames (library_id, local_artist_id, local_name,"
            " credit_name, artist_mbid, confirmed_by_album_key, matcher_version, observed_at)"
            " select library_id, id, name, 'Amberline Collective', %s, 'rel-cedar', 5, %s"
            " from library.local_artists where id = %s", (AMBER, NOW, ids["amber"]))
        connection.execute(
            "insert into library.local_album_musicbrainz_artist_renames (library_id, album_key, local_artist_id)"
            " select library_id, 'rel-cedar', id from library.local_artists where id = %s", (ids["amber"],))
    repository.refresh(observed_at=NOW)
    keys = ("rel-cedar-1", "rel-cedar-amberline-lower", "rel-cedar-guest-singer")
    renamed = {"rel-cedar-1": "Amberline Collective", "rel-cedar-amberline-lower": "Amberline Collective",
               "rel-cedar-guest-singer": None}
    shown = lambda: {key: artist for key, (_title, artist, _number) in _shown_on_tracks(setup_url, *keys).items()}
    assert shown() == renamed
    decide_album(MusicBrainzCorrectionService(repository, now=lambda: NOW), "approve", "rel-cedar", "review")

    assert shown() == renamed
    lower = _track_id(setup_url, "rel-cedar-amberline-lower")
    heard = _listened(setup_url, lower, title="Coda", artist="amberline", album="Amber Cedar", album_artist="Amberline")
    assert (heard["artist"], heard["album_artist"]) == ("Amberline Collective", "Amberline Collective")

    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.local_artist_musicbrainz_renames")
    repository.refresh(observed_at=NOW)
    assert {artist for _title, artist, _number in _shown_on_tracks(setup_url, *keys).values()} == {None}


def test_empty_disc_numbers_filled_in_are_listed_as_missing_disc_numbers(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        for number in (1, 2):
            _propose(connection, "rel-cedar", "disc_number", "0", "2", "track_order", track=number)
    repository.refresh(observed_at=NOW)
    counts = {row["kind"]: (row["albums"], row["rows"]) for row in repository.kinds(sections=("applied",))[0]["applied"]}
    assert counts["disc_missing"] == (1, 2) and not {"track_order", "disc_split"} & set(counts)
    [album] = _kind_page(repository, section="applied", kind="disc_missing", after=None, limit=5)
    assert [(row["field"], row["track_number"], row["current_value"], row["proposed_value"]) for row in album["rows"]] == [
        ("disc_number", 1, "0", "2"), ("disc_number", 2, "0", "2")]


def test_a_title_and_its_credit_row_are_decided_each_on_its_own(monkeypatch):
    # Each row is a separate change; undoing or approving one never touches the other.
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_tracks set title = 'Song 2 (feat. Guest Singer)' where track_key = 'rel-cedar-2'")
    repository.refresh(observed_at=NOW)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    track_two = lambda: {row[0]: row[5] for row in _rows(repository, "rel-cedar") if row[0] in ("title", "artist")
                         and row[1] in ("Song 2 (feat. Guest Singer)", "Amberline")}
    assert track_two() == {"title": "pending", "artist": "pending"}
    title = {"album_key": "rel-cedar", "field": "title", "disc_number": 1, "track_number": 2,
             "current_value": "Song 2 (feat. Guest Singer)", "proposed_value": "Song 2"}
    artist = {"album_key": "rel-cedar", "field": "artist", "disc_number": 1, "track_number": 2,
              "current_value": "Amberline", "proposed_value": "Amberline & Guest Singer"}

    assert service.decide_rows(action="approve", section="review", rows=[title], actor_account_id=None) == 1
    # An approved row reads as applied in the album's rows (its write waits for Bulk Correction).
    assert track_two() == {"title": "applied", "artist": "pending"}
    assert service.decide_rows(action="undo", section="review", rows=[artist], actor_account_id=None) == 1
    assert track_two() == {"title": "applied", "artist": "undone"}
    assert service.decide_rows(action="undo", section="review", rows=[title], actor_account_id=None) == 1
    assert track_two() == {"title": "undone", "artist": "undone"}


def test_an_album_moved_from_a_disc_to_its_own_release_withdraws_the_disc_proposals_and_keeps_approvals(monkeypatch):
    # Decided as disc 2 of a combined release, the album is proposed the combined title and credit; the
    # user approves the title. Its own release then decides it (rule O): the normal refresh withdraws
    # what the combined release proposed and proposes the own release's credit, and the user's
    # approval stays recorded as it was. Invented names.
    setup_url, repository, _ids = _corrections(monkeypatch)
    standalone = "00000000-0000-4000-8000-0000000000d3"
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update integration.musicbrainz_releases set artist_credit = %s where mbid = %s",
                           (json.dumps(_credit("Amberline", "Shade Project")), BOX))
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    repository.refresh(observed_at=NOW)
    before = _rows(repository, "rel-harbor")
    assert ("album", "Harbor Field", "The Harbour Field", "album_title", "review", "pending") in before
    assert any(row[0] == "album_artist" and row[2] == "Amberline & Shade Project" for row in before)
    picked = [{"album_key": "rel-harbor", "field": "album", "disc_number": row["disc_number"],
               "track_number": row["track_number"], "current_value": "Harbor Field", "proposed_value": "The Harbour Field"}
              for row in repository.album_rows(album_key="rel-harbor") if row["field"] == "album"]
    assert service.decide_rows(action="approve", section="review", rows=picked, actor_account_id=None) == 1
    with isolatedPostgres._connect(setup_url) as connection:
        approvals = connection.execute(
            "select field, current_value, proposed_value, decision, decided_at"
            " from library.local_album_musicbrainz_correction_decisions where album_key = 'rel-harbor'").fetchall()
        _store_release(connection, standalone, "Harbor Field", _credit("Shade Project"),
                       [_medium(1, ("Song 1", "Shade Project"), ("Song 2", "Shade Project"))])
        connection.execute(
            "update library.local_album_musicbrainz_releases set release_mbid = %s, disc_position = null,"
            " signals = '{artist_differs,track_count,track_list}' where album_key = 'rel-harbor'", (standalone,))

    repository.refresh(observed_at=NOW)

    after = _rows(repository, "rel-harbor")
    assert not any(row[2] in {"The Harbour Field", "Amberline & Shade Project"} for row in after), "withdrawn"
    assert any(row[0] == "album_artist" and row[2] == "Shade Project" for row in after), "the own release's credit"
    with isolatedPostgres._connect(setup_url) as connection:
        kept = connection.execute(
            "select field, current_value, proposed_value, decision, decided_at"
            " from library.local_album_musicbrainz_correction_decisions where album_key = 'rel-harbor'").fetchall()
    assert kept == approvals, "the user's approval is never touched"


def test_write_to_files_reads_each_albums_applied_and_approved_rows_with_their_files(monkeypatch):
    # The writer pages the albums holding rows to write, then reads one album's rows (applied automatically, or
    # approved) and its compared tracks' files; Auto submit names whoever switched it on and whether that
    # account still owns the library.
    from datetime import timedelta

    from music_app.services.musicbrainz_corrections_write import album_updates

    setup_url, repository, _ids = _corrections(monkeypatch)
    _disc_beside_its_main_album(setup_url)
    with isolatedPostgres._connect(setup_url) as connection:
        # Each track's current file: the rows are written into these.
        connection.execute("insert into library.local_track_files (track_id, private_path, metadata)"
                           " select id, 'C:/Music/' || track_key || '.flac', '{\"scan_cache\": {\"stale\": false}}'::jsonb"
                           " from library.local_tracks")
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    repository.refresh(observed_at=NOW)
    browsing = MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url, "SHARED_LIBRARY_BROWSE_ONLY": True},
        connect=lambda _url: isolatedPostgres._connect(setup_url))

    # Display only (nothing stored yet): nothing is approved, so nothing is written; the album says so.
    assert repository.write_albums(after=None, limit=5) == [] and service.write_count() == 0
    assert repository.album_write(album_key="rel-cedar")["rows"] == []
    assert service.get_correction(album_key="rel-cedar")["writes_automatic"] is False
    # Picked rows are the user's own choice: every row the user may pick is read.
    assert [row["field"] for row in repository.album_write(album_key="rel-cedar", picked=True)["rows"]] == ["title"]

    # "Write in tags": the automatic changes are written too, read with the next statement.
    library_writes_tags(setup_url, True)
    assert service.get_correction(album_key="rel-cedar")["writes_automatic"] is True
    listed = repository.write_albums(after=None, limit=1)
    rest = repository.write_albums(after=(listed[0]["sort_title"], listed[0]["album_key"]), limit=5)
    assert sorted(album["album_key"] for album in listed + rest) == ["rel-cedar", "rel-harbor"]
    assert sum(album["row_count"] for album in listed + rest) == service.write_count() == 3
    assert repository.rows_to_write() == 3 and browsing.rows_to_write() == 0
    assert browsing.kinds(sections=("applied",))[1] == 0, "a process that only browses a shared library writes nothing"

    cedar = repository.album_write(album_key="rel-cedar")
    assert [(row["field"], row["track_number"]) for row in cedar["rows"]] == [("title", 1)], \
        "the automatic case change; the artist change still waits"
    assert all(track["path"] for track in cedar["tracks"]) and cedar["album_id"] and cedar["library_id"]
    updates, count = album_updates(cedar)
    assert count == 1 and list(updates.values()) == [{"title": "Don’t Wander"}]

    artist = {"album_key": "rel-cedar", "field": "artist", "disc_number": 1, "track_number": 2,
              "current_value": "Amberline", "proposed_value": "Amberline & Guest Singer"}
    service.decide_rows(action="approve", section="review", rows=[artist], actor_account_id=None)
    written = lambda: [(row["field"], row["track_number"])  # noqa: E731
                       for row in repository.album_write(album_key="rel-cedar")["rows"]]
    assert written() == [("title", 1), ("artist", 2)] and service.write_count() == 4
    library_writes_tags(setup_url, False)
    assert written() == [("artist", 2)], "Display only writes the approved change alone"
    assert [album["album_key"] for album in repository.write_albums(after=None, limit=5)] == ["rel-cedar"]
    assert service.write_count() == 1
    assert repository.album_write(album_key="rel-else") == {
        "library_id": None, "album_id": None, "album_title": None, "artist_name": None, "year": None, "edition": None, "rows": [], "tracks": []}

    with isolatedPostgres._connect(setup_url) as connection:
        owner_id = connection.execute("select owner_account_id from library.libraries limit 1").fetchone()[
            "owner_account_id"]
    service.save_queue_settings(auto_submit_bulks=True, actor_account_id=owner_id)
    settings = repository.auto_submit()
    assert (settings["auto_submit_bulks"], settings["changed_by_account_id"], settings["changed_by_owner"]) == (
        True, owner_id, True)
    assert settings["changed_at"] <= NOW + timedelta(seconds=1)


def test_0421_marks_only_albums_with_an_approved_decision_once(monkeypatch):
    # The approved rows' write group is stored by the background refresh: 0421 marks the albums holding an
    # approval, never one with only an undone row or automatic rows, and a second run marks nothing more.
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_tracks set title = 'song 1' where track_key = 'rel-harbor-1'")
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    repository.refresh(observed_at=NOW)
    artist = {"album_key": "rel-cedar", "field": "artist", "disc_number": 1, "track_number": 2,
              "current_value": "Amberline", "proposed_value": "Amberline & Guest Singer"}
    service.decide_rows(action="approve", section="review", rows=[artist], actor_account_id=None)
    harbor = [row for row in repository.album_rows(album_key="rel-harbor") if row["mode"] == "auto"][:1]
    assert harbor, "rel-harbor holds an automatic row"
    service.decide_rows(action="undo", section="applied", rows=[{"album_key": "rel-harbor", **{
        field: harbor[0][field] for field in ("field", "disc_number", "track_number", "current_value", "proposed_value")}}],
        actor_account_id=None)

    sql = (__import__("pathlib").Path(__file__).resolve().parents[2] / "migrations" / "postgres"
           / "0421_store_approved_musicbrainz_corrections_to_write.sql").read_text(encoding="utf-8")
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute(sql)
        connection.execute(sql)
        marked = [row["album_key"] for row in connection.execute(
            "select albums.album_key from library.musicbrainz_correction_refresh_marks marks"
            " join library.local_albums albums on albums.id = marks.album_id")]
    assert marked == ["rel-cedar"]


SPLIT_MIGRATION = (__import__("pathlib").Path(__file__).resolve().parents[2] / "migrations" / "postgres"
                   / "0436_mark_musicbrainz_corrections_for_split_disc_siblings.sql")


def _marked(connection):
    return {row["album_key"] for row in connection.execute(
        "select albums.album_key from library.musicbrainz_correction_refresh_marks marks"
        " join library.local_albums albums on albums.id = marks.album_id")}


def test_a_disc_decision_marks_the_albums_holding_the_releases_other_discs(monkeypatch):
    # A double album split into two local albums: deciding, moving or dropping one half refreshes the other, whose
    # disc title depends on it (matcher 12).
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    other = "00000000-0000-4000-8000-0000000000c3"
    with isolatedPostgres._connect(setup_url) as connection:
        _store_group(connection)
        _store_release(connection, RELEASE, "Amber Cedar", _credit("Amberline"),
                       [_medium(1, ("one", "Amberline")), _medium(2, ("two", "Amberline"))])
        _store_release(connection, other, "Amber Cedar (Reissue)", _credit("Amberline"), [_medium(1, ("one", "Amberline"))])
        _decide(connection, "rel-cedar", disc_position=1)
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        _decide(connection, "rel-harbor", disc_position=2)
        assert _marked(connection) == {"rel-cedar", "rel-harbor"}

        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute("update library.local_album_musicbrainz_releases set release_mbid = %s, disc_position = 1"
                           " where album_key = 'rel-harbor'", (other,))
        assert _marked(connection) == {"rel-cedar", "rel-harbor"}, "the half it left"

        connection.execute("update library.local_album_musicbrainz_releases set release_mbid = %s, disc_position = 2"
                           " where album_key = 'rel-harbor'", (RELEASE,))
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute("update library.local_album_musicbrainz_releases set match_quality = 'reordered', track_order_differs = true"
                           " where album_key = 'rel-harbor'")
        assert "rel-cedar" not in _marked(connection), "a change that keeps the disc marks no sibling"

        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute("delete from library.local_album_musicbrainz_releases where album_key = 'rel-harbor'")
        assert _marked(connection) == {"rel-cedar", "rel-harbor"}

        # The migration marks the halves already stored once.
        _decide(connection, "rel-harbor", disc_position=2)
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute(SPLIT_MIGRATION.read_text(encoding="utf-8"))
        assert _marked(connection) == {"rel-cedar", "rel-harbor"}


        # 0435: a named edition's year is stored with its own kind; only the three kinds are.
        connection.execute("update library.local_album_musicbrainz_releases set edition_year = 2001,"
                           " edition_kind = 'edition' where album_key = 'rel-cedar'")
        with pytest.raises(Exception, match="edition_kind"):
            with connection.transaction():
                connection.execute("update library.local_album_musicbrainz_releases set edition_year = 2001,"
                                   " edition_kind = 'reissue' where album_key = 'rel-cedar'")


def test_the_split_sibling_migration_adds_one_keyed_trigger_and_marks_only():
    sql = " ".join(SPLIT_MIGRATION.read_text(encoding="utf-8").lower().split())
    assert sql.startswith("-- depends on: 0260_bound_musicbrainz_correction_reads.sql")
    assert "sibling.release_mbid in (" in sql, "found through the decisions' release index"
    assert "after update of state, release_mbid, disc_position" in sql
    assert "update library." not in sql and "delete from" not in sql


def test_a_broken_file_that_stayed_shows_why_on_its_waiting_row(monkeypatch):
    from music_app.services.musicbrainz_file_steps import finish_step, record_step

    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_tracks set duration_seconds = 0 where track_key = 'rel-cedar-2'")
    repository.refresh(observed_at=NOW)

    def broken_row():
        [album] = _kind_page(repository, section="review", kind="broken_file", after=None, limit=10)
        [row] = album["rows"]
        return row["track_number"], row["state"], row["reason"]

    assert broken_row() == (2, "pending", None)

    def removal(state, reason, track=2):
        with isolatedPostgres._connect(setup_url) as connection:
            step = record_step(connection, library_id=1, album_key="rel-cedar", kind="trash", request_id=None,
                               moves=[{"source": "x", "disc_number": 1, "track_number": track}])
            finish_step(connection, step, state, reason)

    removal("failed", "Song 2.flac plays now, so it was not removed.")
    removal("failed", "another track's reason", track=1)
    assert broken_row() == (2, "pending", "Song 2.flac plays now, so it was not removed.")
    removal("cancelled", None)
    assert broken_row() == (2, "pending", None), "only its latest removal speaks for it"


def _bonus_disc(setup_url, diagnostic="bonus_disc_of_local_album"):
    """rel-harbor, disc 2 of the box set, is decided as the bonus disc of rel-cedar, the other album of its artist
    decided to the same release group."""
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_album_musicbrainz_releases set diagnostic = %s"
                           " where album_key = 'rel-harbor'", (diagnostic,))


def _keep_apart(setup_url):
    """The Edits Queue's Remove of the bonus-disc item: an exception on the bonus album itself."""
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into library.local_album_tag_exceptions (library_id, album_key, field, local_track_id, user_value,"
            " musicbrainz_value, release_mbid, origin, created_at)"
            " select library_id, 'rel-harbor', 'bonus_disc', null, 'rel-cedar', %s, %s, 'removed_correction', %s"
            " from library.local_albums where album_key = 'rel-harbor'", (f"{BOX}:2", BOX, NOW))


def _disc_beside_its_main_album(setup_url):
    """rel-harbor takes its disc number on both songs: the library holds the album it is a further disc of, kept apart."""
    _bonus_disc(setup_url)
    _keep_apart(setup_url)


def _disc_rows(repository, album_key):
    return {row[0] for row in _rows(repository, album_key)} & {"disc_number", "disc_subtitle", "track_number"}


def test_a_bonus_disc_of_another_local_album_is_one_waiting_item_on_that_album(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    repository.refresh(observed_at=NOW)
    assert "bonus_disc" not in {row[0] for row in _rows(repository, "rel-cedar")}

    _bonus_disc(setup_url)  # the decision's diagnostic alone marks both albums
    repository.refresh(observed_at=NOW)

    assert [row for row in _rows(repository, "rel-cedar") if row[0] == "bonus_disc"] == [
        ("bonus_disc", "rel-harbor", f"{BOX}:2", "bonus_disc_of_album", "review", "pending")]
    # The bonus album's own disc number and track numbers come with the item.
    assert not _disc_rows(repository, "rel-harbor")


def test_a_bonus_disc_kept_apart_drops_the_item_and_is_its_own_disc_again(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    _bonus_disc(setup_url)
    repository.refresh(observed_at=NOW)

    _keep_apart(setup_url)  # marks the bonus album (0271) and its main album (0440)
    repository.refresh(observed_at=NOW)

    assert "bonus_disc" not in {row[0] for row in _rows(repository, "rel-cedar")}
    assert _disc_rows(repository, "rel-harbor")


_BONUS_ITEM = {"album_key": "rel-cedar", "field": "bonus_disc", "disc_number": 0, "track_number": 0,
               "current_value": "rel-harbor", "proposed_value": f"{BOX}:2"}


def _kept_apart(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        return [(row["album_key"], row["user_value"], row["musicbrainz_value"], row["origin"])
                for row in connection.execute(
                    "select album_key, user_value, musicbrainz_value, origin from library.local_album_tag_exceptions"
                    " where field = 'bonus_disc'").fetchall()]


def test_removing_the_bonus_disc_item_keeps_the_bonus_album_apart(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    _bonus_disc(setup_url)
    repository.refresh(observed_at=NOW)

    assert repository.decide(decision="undone", from_states=("pending",), rows=[_BONUS_ITEM],
                             actor_account_id=None, observed_at=NOW) == 1

    # The dismissal is kept on the bonus album itself, one per pair, so a second bonus album keeps its own.
    assert _kept_apart(setup_url) == [("rel-harbor", "rel-cedar", f"{BOX}:2", "removed_correction")]
    repository.refresh(observed_at=NOW)
    assert "bonus_disc" not in {row[0] for row in _rows(repository, "rel-cedar")}
    assert _disc_rows(repository, "rel-harbor")


def test_approving_the_bonus_disc_item_keeps_nothing_apart(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    _bonus_disc(setup_url)
    repository.refresh(observed_at=NOW)

    assert repository.decide(decision="approved", from_states=("pending",), rows=[_BONUS_ITEM],
                             actor_account_id=None, observed_at=NOW) == 1

    assert _kept_apart(setup_url) == []
    # Approving joins nothing by itself: both albums keep their songs until the files are written, so the item
    # reads "approved", not "applied".
    assert [row[5] for row in _rows(repository, "rel-cedar") if row[0] == "bonus_disc"] == ["approved"]
    with isolatedPostgres._connect(setup_url) as connection:
        assert connection.execute("select count(*) as joins from library.album_bonus_joins").fetchone()["joins"] == 0
        assert {row["album_key"] for row in connection.execute(
            "select albums.album_key from library.local_albums albums where albums.album_key in ('rel-cedar',"
            " 'rel-harbor') and exists (select 1 from library.local_tracks held where held.album_id = albums.id)"
        ).fetchall()} == {"rel-cedar", "rel-harbor"}


def _bonus_files(setup_url):
    """Each track of rel-cedar and rel-harbor gets a file in its album's own folder, read with the main album's tags."""
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums where album_key = 'rel-cedar'"
                                        ).fetchone()["library_id"]
        root_id = connection.execute(
            "insert into library.library_roots (library_id, root_path, root_kind, is_active)"
            " values (%s, 'C:\\fixture', 'main_library', true) returning id", (library_id,)).fetchone()["id"]
        entry = json.dumps({"scan_cache": {"file_entry": {"genre": "Art Rock", "album_artist": "Amberline"}}})
        for album_key, folder in (("rel-cedar", "Cedar"), ("rel-harbor", "Harbor")):
            for track in connection.execute(
                    "select tracks.id, tracks.track_number from library.local_tracks tracks join library.local_albums"
                    " albums on albums.id = tracks.album_id where albums.album_key = %s", (album_key,)).fetchall():
                name = f"{folder}\\{track['track_number']:02}.flac"
                connection.execute(
                    "insert into library.local_track_files (track_id, library_root_id, private_path, relative_path,"
                    " metadata) values (%s, %s, %s, %s, %s::jsonb)",
                    (track["id"], root_id, f"C:\\fixture\\{name}", name, entry))


def test_the_bonus_disc_item_reads_both_albums_and_the_edition_again_by_key(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    _bonus_disc(setup_url)
    _bonus_files(setup_url)

    item = repository.bonus_disc_item(album_key="rel-cedar", bonus_key="rel-harbor", value=f"{BOX}:2")

    assert (item["disc_position"], [medium["position"] for medium in item["media"]]) == (2, [1, 2])
    assert (item["main"]["folder"], item["main"]["album_artist"], item["main"]["genres"]) == (
        "C:\\fixture\\Cedar", "Amberline", ["Art Rock"])
    assert [track["path"] for track in item["main"]["tracks"]] == ["C:\\fixture\\Cedar\\01.flac",
                                                                   "C:\\fixture\\Cedar\\02.flac"]
    assert [track["path"] for track in item["bonus"]["tracks"]] == ["C:\\fixture\\Harbor\\01.flac",
                                                                    "C:\\fixture\\Harbor\\02.flac"]
    # Another disc, or a pair kept apart since, is no longer the item: nothing is read.
    assert repository.bonus_disc_item(album_key="rel-cedar", bonus_key="rel-harbor", value=f"{BOX}:3") is None
    _keep_apart(setup_url)
    assert repository.bonus_disc_item(album_key="rel-cedar", bonus_key="rel-harbor", value=f"{BOX}:2") is None


@pytest.mark.parametrize("change", [
    "update library.local_album_musicbrainz_releases set diagnostic = null where album_key = 'rel-harbor'",
    "delete from library.local_album_musicbrainz_releases where album_key = 'rel-harbor'",
    # Another artist's album is no main album of this one.
    "update library.local_albums set artist_id = (select id from library.local_artists where artist_key = 'other')"
    " where album_key = 'rel-cedar'",
], ids=["no-longer-bonus", "undecided", "other-artist"])
def test_the_item_goes_when_the_album_is_no_longer_a_bonus_disc_of_it(monkeypatch, change):
    setup_url, repository, _ids = _corrections(monkeypatch)
    _bonus_disc(setup_url)
    repository.refresh(observed_at=NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(change)
    repository.refresh(observed_at=NOW)

    assert "bonus_disc" not in {row[0] for row in _rows(repository, "rel-cedar")}


def album_write_moves(repository, album_key):
    from music_app.services.musicbrainz_corrections_write import folder_moves

    return folder_moves(repository.album_write(album_key=album_key, picked=True))


def test_a_track_in_another_albums_folder_waits_to_move_until_its_folder_is_its_own(monkeypatch):
    # The first song's file sits among ten files of another album: its folder row waits for approval. The
    # folder's stored count and the file's path mark the album, so the row goes once the file is in a folder of
    # its own, and once the other files leave the shared folder.
    setup_url, _repository, ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        tracks = connection.execute(
            "select tracks.id, tracks.title, tracks.library_id, albums.title as album"
            " from library.local_tracks tracks join library.local_albums albums on albums.id = tracks.album_id"
            " where albums.album_key = 'rel-cedar' order by tracks.track_number").fetchall()
        _store_release(connection, RELEASE, tracks[0]["album"], _credit("Robin Example"),
                       [_medium(1, *((track["title"], "Robin Example") for track in tracks))])
        _decide(connection, "rel-cedar")
        library_id = tracks[0]["library_id"]
        root_id = connection.execute(
            "insert into library.library_roots (library_id, root_path, root_kind, is_active)"
            " values (%s, 'C:\\fixture\\Harbor', 'main_library', true) returning id", (library_id,)).fetchone()["id"]
        for index, track in enumerate(tracks, start=1):
            folder = "Shared Album" if index == 1 else "Amber Cedar"
            connection.execute(
                "insert into library.local_track_files (track_id, library_root_id, private_path, metadata)"
                " values (%s, %s, %s, '{}'::jsonb)", (track["id"], root_id, f"C:\\fixture\\Harbor\\{folder}\\{index:02}.mp3"))
        for folder, count in (("c:/fixture/harbor/shared album", 11), ("c:/fixture/harbor/amber cedar", len(tracks) - 1)):
            connection.execute(
                "insert into library.local_folder_file_counts (library_id, folder_key, audio_file_count,"
                " other_file_count, counted_at) values (%s, %s, %s, 0, %s)", (library_id, folder, count, NOW))
        # The other album's ten files, in the shared folder.
        connection.execute(
            "insert into library.local_track_files (track_id, library_root_id, private_path, metadata)"
            " select (select min(tracks.id) from library.local_tracks tracks join library.local_albums albums"
            "         on albums.id = tracks.album_id where albums.album_key = 'rel-harbor'), %s,"
            " 'C:\\fixture\\Harbor\\Shared Album\\other ' || number || '.mp3', '{}'::jsonb"
            " from generate_series(1, 10) number", (root_id,))
    repository = MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    repository.refresh(observed_at=NOW)

    def folder_rows():
        return [row for row in _rows(repository, "rel-cedar") if row[0] == "folder"]

    def compared_with(change, *values):
        """The folder rows after a change to what the shared folder's other files are."""
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute(change, values)
            connection.execute("insert into library.musicbrainz_correction_refresh_marks (album_id)"
                               " select id from library.local_albums where album_key = 'rel-cedar'")
        repository.refresh(observed_at=NOW)
        return [row[3] for row in folder_rows()]

    # Many albums' songs are there: no album's folder. Another disc or edition of its own release is there.
    others = ("update library.local_track_files set metadata = jsonb_build_object('scan_cache', jsonb_build_object('stale', %s::boolean))"
              " where private_path like '%%other _.mp3'")
    assert compared_with(others, True) == []
    assert compared_with(others, False) == ["release_folder"]
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.local_album_musicbrainz_releases where album_key = 'rel-harbor'")
        _decide(connection, "rel-harbor")
    assert compared_with("select 1") == []
    assert compared_with("delete from library.local_album_musicbrainz_releases where album_key = 'rel-harbor'") == [
        "release_folder"]
    # The other album is this one's other disc by its title, whatever release it is matched to.
    with isolatedPostgres._connect(setup_url) as connection:
        [title] = connection.execute("select title from library.local_albums where album_key = 'rel-harbor'").fetchone().values()
    retitle = "update library.local_albums set title = %s where album_key = 'rel-harbor'"
    assert compared_with(retitle, f"{tracks[0]['album']} - Disc 2") == []
    assert compared_with(retitle, title) == ["release_folder"]
    assert folder_rows() == [("folder", "shared", "1:1", "release_folder", "review", "pending")]
    with isolatedPostgres._connect(setup_url) as connection:
        named = connection.execute(
            "select local_track_id from library.local_album_musicbrainz_correction_rows"
            " where album_key = 'rel-cedar' and field = 'folder'").fetchone()
    assert named["local_track_id"] == tracks[0]["id"], "the row names its track, for the folder the user names"

    # The other album in the shared folder is the artist's own, so the folder above it is proposed.
    def proposed():
        with isolatedPostgres._connect(setup_url) as connection:
            return [row["parent_path"] for row in connection.execute(
                "select parent_path from library.local_album_musicbrainz_move_targets where album_key = 'rel-cedar'")]

    assert proposed() == ["C:\\fixture\\Harbor"]
    # Another artist's album there tells nothing.
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_albums set artist_id = %s where album_key = 'rel-harbor'", (ids["other"],))
        connection.execute("delete from library.local_album_musicbrainz_move_targets where album_key = 'rel-cedar'")
    assert compared_with("select 1") == ["release_folder"]
    # No other album of the artist tells where to put it: nothing is proposed, and the row cannot be approved.
    def approve():
        [album] = repository.kind_pages(section="review", kinds=["release_folder"], after=None, limit=10,
                                        rows=50)["release_folder"]["albums"]
        [row] = album["rows"]
        return row, repository.decide(decision="approved", from_states=("pending",), actor_account_id=None, observed_at=NOW,
                                      rows=[{"album_key": "rel-cedar", **{field: row[field] for field in (
                                          "field", "disc_number", "track_number", "current_value", "proposed_value")}}])

    row, decided = approve()
    assert (row["move_parent"], decided) == (None, 0)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    # Nor with its album, whose other changes are approved, or with Approve all.
    assert decide_album(service, "approve", "rel-cedar", "review") == 3, "the album's artist and both songs'"
    assert [row[5] for row in folder_rows()] == ["pending"]
    decide_all(service, action="approve", section="review")
    assert [row[5] for row in folder_rows()] == ["pending"]
    # Two of the artist's other albums stand in one folder, a third in another: the next comparison proposes theirs.
    with isolatedPostgres._connect(setup_url) as connection:
        for index, folder in enumerate(("Example\\One", "Example\\Two\\CD 1", "Old\\Three")):
            connection.execute(
                "with album as (insert into library.local_albums (library_id, album_key, title, artist_id)"
                " select library_id, 'beside-' || %(index)s, 'Beside ' || %(index)s, artist_id"
                " from library.local_albums where album_key = 'rel-cedar' returning id, library_id, artist_id),"
                " track as (insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, track_number)"
                " select library_id, id, artist_id, 'beside-track-' || %(index)s, 'Song', 1 from album returning id)"
                " insert into library.local_track_files (track_id, library_root_id, private_path, metadata)"
                " select id, %(root)s, %(path)s, '{}'::jsonb from track",
                {"index": index, "root": root_id, "path": f"C:\\fixture\\Harbor\\{folder}\\01.mp3"})
        connection.execute("update library.local_album_musicbrainz_corrections set signature = 'older'"
                           " where album_key = 'rel-cedar'")
        connection.execute("insert into library.musicbrainz_correction_refresh_marks (album_id)"
                           " select id from library.local_albums where album_key = 'rel-cedar'")
    repository.refresh(observed_at=NOW)
    row, decided = approve()
    assert (row["move_parent"], row["move_folder_custom"], decided) == ("C:\\fixture\\Harbor\\Example", False, 1)
    # Approved, not applied, in album details and in the queue: the file moves with the next write.
    assert folder_rows() == [("folder", "shared", "1:1", "release_folder", "review", "approved")]
    [album] = repository.kind_pages(section="review", kinds=["release_folder"], after=None, limit=10,
                                    rows=50)["release_folder"]["albums"]
    assert [listed["state"] for listed in album["rows"]] == ["approved"]
    # Undone as album details list it, and redone from there, it is approved again.
    [listed] = [row for row in service.get_correction(album_key="rel-cedar")["corrections"] if row["field"] == "folder"]
    change = {"album_key": "rel-cedar", **{name: listed[name] for name in (
        "field", "disc_number", "track_number", "current_value", "proposed_value")}}
    for action, section, state in (("undo", "review", "undone"), ("redo", "applied", "approved")):
        assert service.decide_rows(action=action, section=section, rows=[change], actor_account_id=None) == 1
        assert [row[5] for row in folder_rows()] == [state]
    move = album_write_moves(repository, "rel-cedar")[0]
    assert (move["parent_path"], move["folder_name"]) == (
        "C:\\fixture\\Harbor\\Example", f"1993 - Robin Example - {tracks[0]['album']}"), "written where it shows"
    assert repository.decide(decision=None, from_states=("approved",), actor_account_id=None, observed_at=NOW, rows=[{
        "album_key": "rel-cedar", **{field: row[field] for field in (
            "field", "disc_number", "track_number", "current_value", "proposed_value")}}]) == 1

    # The user names the folder to hold the album folder: saved by key, listed on the row, cleared again.
    saved = {"album_key": "rel-cedar", "local_track_id": tracks[0]["id"], "parent_path": "X:\\Library\\Scores",
             "folder_name": "Amber Cedar", "folder_name_custom": True, "actor_account_id": None, "observed_at": NOW}
    assert repository.save_move_target(**saved) is True
    assert repository.save_move_target(**{**saved, "local_track_id": tracks[1]["id"]}) is False, "no folder row"
    # A move that was refused says why on the row of its track.
    from music_app.services.musicbrainz_file_steps import finish_step, record_step
    with isolatedPostgres._connect(setup_url) as connection:
        for track, reason in ((tracks[0], "That folder doesn't exist"), (tracks[1], "another track's")):
            step = record_step(connection, library_id=library_id, album_key="rel-cedar", kind="relocate", request_id=None,
                               moves=[{"track_id": track["id"], "source": "x"}])
            finish_step(connection, step, "failed", reason)
    page = repository.kind_pages(section="review", kinds=["release_folder"], after=None, limit=10, rows=50)
    album = page["release_folder"]["albums"][0]
    assert [row["reason"] for row in album["rows"]] == ["That folder doesn't exist"]
    assert album["folder_name"] == f"1993 - Robin Example - {tracks[0]['album']}", "year - artist - album"
    assert [(row["local_track_id"], row["move_parent"], row["move_folder"], row["move_folder_custom"])
            for row in album["rows"]] == [(tracks[0]["id"], "X:\\Library\\Scores", "Amber Cedar", True)]
    assert decide_album(service, "approve", "rel-cedar", "review") == 1, "named: it can be approved"
    decide_all(service, action="unapprove", section="review")
    assert [row[5] for row in folder_rows()] == ["pending"]
    assert repository.save_move_target(**{**saved, "parent_path": "", "folder_name": ""}) is True
    album = repository.kind_pages(section="review", kinds=["release_folder"], after=None, limit=10,
                                  rows=50)["release_folder"]["albums"][0]
    assert album["rows"][0]["move_parent"] is None, "cleared"
    assert repository.save_move_target(**saved) is True

    # The other album's files leave: the folder's count falls to the found track alone, which marks the album.
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_folder_file_counts set audio_file_count = 1"
                           " where folder_key = 'c:/fixture/harbor/shared album'")
    repository.refresh(observed_at=NOW)
    # No longer in another album's folder: the album's own file outside its album folder, both in the main
    # library, so the "Album in multiple folders" row waits for approval in place of the release-folder row.
    assert folder_rows() == [("folder", "Shared Album", "Amber Cedar", "album_folder", "review", "pending")], \
        "its folder holds only its own file now"
    [row] = repository.kind_pages(section="review", kinds=["album_folder"], after=None, limit=10,
                                  rows=50)["album_folder"]["albums"][0]["rows"]
    assert (row["move_from"], row["move_home"]) == ("Shared Album", "C:\\fixture\\Harbor\\Amber Cedar")
    assert row["move_parent"] is None, "the folder named for the found track is not the album's"
    assert album_write_moves(repository, "rel-cedar") == [], "not approved: nothing moves"
    # One named now is the whole path of the folder its files go to.
    assert repository.save_move_target(**{**saved, "parent_path": "C:\\fixture\\Harbor\\Elsewhere"}) is True
    [row] = repository.kind_pages(section="review", kinds=["album_folder"], after=None, limit=10,
                                  rows=50)["album_folder"]["albums"][0]["rows"]
    assert row["move_parent"] == "C:\\fixture\\Harbor\\Elsewhere"

    # Another album's files arrive again, then the found track's file moves into the album's folder.
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_folder_file_counts set audio_file_count = 11"
                           " where folder_key = 'c:/fixture/harbor/shared album'")
    repository.refresh(observed_at=NOW)
    assert len(folder_rows()) == 1
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_track_files set private_path = 'C:\\fixture\\Harbor\\Amber Cedar\\01.mp3'"
                           " where track_id = %s", (tracks[0]["id"],))
        connection.execute("update library.local_folder_file_counts set audio_file_count = %s"
                           " where folder_key = 'c:/fixture/harbor/amber cedar'", (len(tracks),))
    repository.refresh(observed_at=NOW)
    assert folder_rows() == [], "moved into the album's own folder"


def test_an_albums_files_outside_its_folder_move_in_on_their_own_only_from_a_secondary_root(monkeypatch):
    # The last song's file waits in New Arrivals, the others in the album's main-library folder: one row moves it
    # in without approval. Once the album folder is a New Arrivals folder too, the row waits. Once the file is in
    # the album folder, the row goes.
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        tracks = connection.execute(
            "select tracks.id, tracks.title, tracks.library_id, albums.title as album"
            " from library.local_tracks tracks join library.local_albums albums on albums.id = tracks.album_id"
            " where albums.album_key = 'rel-cedar' order by tracks.track_number").fetchall()
        assert len(tracks) >= 2
        _store_release(connection, RELEASE, tracks[0]["album"], _credit("Robin Example"),
                       [_medium(1, *((track["title"], "Robin Example") for track in tracks))])
        _decide(connection, "rel-cedar")
        library_id = tracks[0]["library_id"]
        roots = {kind: connection.execute(
            "insert into library.library_roots (library_id, root_path, root_kind, is_active)"
            " values (%s, %s, %s, true) returning id", (library_id, path, kind)).fetchone()["id"]
            for kind, path in (("main_library", "C:\\fixture\\Music"), ("new_arrivals", "C:\\fixture\\Inbox"))}
        last = len(tracks)
        for index, track in enumerate(tracks, start=1):
            root, path = (("new_arrivals", f"C:\\fixture\\Inbox\\Amber Cedar extra\\{index:02}.mp3") if index == last
                          else ("main_library", f"C:\\fixture\\Music\\Amber Cedar\\{index:02}.mp3"))
            connection.execute(
                "insert into library.local_track_files (track_id, library_root_id, private_path, metadata)"
                " values (%s, %s, %s, '{}'::jsonb)", (track["id"], roots[root], path))
    repository = MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    repository.refresh(observed_at=NOW)

    def folder_rows():
        return [row for row in _rows(repository, "rel-cedar") if row[0] == "folder"]

    assert folder_rows() == [("folder", "Amber Cedar extra", "Amber Cedar", "album_folder", "auto", "applied")]

    def listed_home(section):
        page = repository.kind_pages(section=section, kinds=["album_folder"], after=None, limit=10, rows=50)["album_folder"]
        return [row["move_home"] for album in page["albums"] for row in album["rows"]]

    assert listed_home("applied") == ["C:\\fixture\\Music\\Amber Cedar"], "the whole path of the album folder"
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_track_files set library_root_id = %s, private_path ="
                           " replace(private_path, 'C:\\fixture\\Music', 'C:\\fixture\\Inbox')"
                           " where private_path like 'C:\\\\fixture\\\\Music%%'", (roots["new_arrivals"],))
    repository.refresh(observed_at=NOW)
    assert [row[4] for row in folder_rows()] == ["review"], "both in New Arrivals: it waits"
    assert listed_home("review") == ["C:\\fixture\\Inbox\\Amber Cedar"], "where the files are now"
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_track_files set private_path ="
                           " replace(private_path, 'Amber Cedar extra', 'Amber Cedar')")
    repository.refresh(observed_at=NOW)
    assert folder_rows() == [], "in one folder now"


@pytest.mark.parametrize("decision", [None, "approved"])
def test_a_folder_row_between_two_disc_folders_goes_at_the_next_refresh_unless_it_was_decided(monkeypatch, decision):
    """The row an earlier rule stored: the marking migration names its album alone, and Problematic Files' item that
    lists it; the refresh then compares it again and proposes no move. A row a person decided on stays as decided."""
    from pathlib import Path

    from music_app.services import album_separation

    [migration] = (Path(__file__).resolve().parents[2] / "migrations" / "postgres").glob(
        "*_mark_albums_of_proposed_folder_moves.sql")
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        tracks = connection.execute(
            "select tracks.id, tracks.title, tracks.library_id, tracks.album_id, albums.title as album"
            " from library.local_tracks tracks join library.local_albums albums on albums.id = tracks.album_id"
            " where albums.album_key = 'rel-cedar' order by tracks.track_number").fetchall()
        _store_release(connection, RELEASE, tracks[0]["album"], _credit("Robin Example"),
                       [_medium(1, *((track["title"], "Robin Example") for track in tracks))])
        _decide(connection, "rel-cedar")
        library_id, album_id = tracks[0]["library_id"], tracks[0]["album_id"]
        root = connection.execute(
            "insert into library.library_roots (library_id, root_path, root_kind, is_active)"
            " values (%s, 'C:\\fixture\\Music', 'main_library', true) returning id", (library_id,)).fetchone()["id"]
        for index, track in enumerate(tracks, start=1):
            folder = "Amber Cedar (CD2) - Live" if index == len(tracks) else "Amber Cedar (CD1) - Studio"
            connection.execute(
                "insert into library.local_track_files (track_id, library_root_id, private_path, metadata)"
                " values (%s, %s, %s, '{}'::jsonb)", (track["id"], root, f"C:\\fixture\\Music\\{folder}\\{index:02}.mp3"))
    repository = MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))

    def folder_rows():
        with isolatedPostgres._connect(setup_url) as connection:
            return [(row["current_value"], row["proposed_value"]) for row in connection.execute(
                "select current_value, proposed_value from library.local_album_musicbrainz_correction_rows"
                " where kind = 'album_folder'").fetchall()]

    with monkeypatch.context() as earlier:
        earlier.setattr(album_separation, "_discs_of_one_folder", lambda _left, _right: False)
        repository.refresh(observed_at=NOW)
    stored = [("Amber Cedar (CD2) - Live", "Amber Cedar (CD1) - Studio")]
    assert folder_rows() == stored
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_album_musicbrainz_corrections set signature = 'an earlier rule'")
        if decision:
            connection.execute(
                "insert into library.local_album_musicbrainz_correction_decisions (library_id, album_key, field,"
                " current_value, proposed_value, decision, decided_at) values (%s, 'rel-cedar', 'folder', %s, %s, %s, %s)",
                (library_id, *stored[0], decision, NOW))
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute(
            "insert into library.problematic_index_items (library_id, item_key, album_id, sort_name, sort_artist, sort_year,"
            " sort_key, search_text, item) select %s, 'album:' || id, id, title, '', '', id::text, '', jsonb_build_object("
            "'problem_reasons', jsonb_build_array(case when id = %s then 'Album in multiple folders' else 'Year mismatch' end))"
            " from library.local_albums on conflict (library_id, item_key) do update set item = excluded.item",
            (library_id, album_id))
        connection.execute("delete from library.problematic_index_dirty_albums")
        for _again in range(2):
            connection.execute(migration.read_text(encoding="utf-8"))
        marks = [row["album_id"] for row in connection.execute(
            "select album_id from library.musicbrainz_correction_refresh_marks").fetchall()]
        listed = [row["album_id"] for row in connection.execute(
            "select album_id from library.problematic_index_dirty_albums").fetchall()]
    assert marks == ([] if decision else [album_id]), "one album, once"
    assert listed == [album_id]

    repository.refresh(observed_at=NOW)

    assert folder_rows() == (stored if decision else [])


def test_a_refresh_of_every_compared_album_is_checked_off_as_the_refresh_drains_it(monkeypatch):
    # A run (0456) marks two albums; a change marks one of them again outside the run. The settings read says how
    # far the run is; each batch the refresh clears counts its own run's marks, and the finished run is not shown.
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    repository = MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    with isolatedPostgres._connect(setup_url) as connection:
        albums = connection.execute("select id, library_id from library.local_albums order by id limit 2").fetchall()
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        run = connection.execute(
            "insert into library.musicbrainz_correction_refresh_runs (library_id, reason, total_albums)"
            " values (%s, 'rules-test', 2) returning id", (albums[0]["library_id"],)).fetchone()["id"]
        for album in albums:
            connection.execute("insert into library.musicbrainz_correction_refresh_marks (album_id, run_id)"
                               " values (%s, %s)", (album["id"], run))
        connection.execute("insert into library.musicbrainz_correction_refresh_marks (album_id) values (%s)",
                           (albums[0]["id"],))

    shown = repository.settings()
    assert (shown["refresh_checked"], shown["refresh_total"]) == (0, 2)

    repository.refresh(observed_at=NOW)

    with isolatedPostgres._connect(setup_url) as connection:
        done = connection.execute("select checked_albums, completed_at from library.musicbrainz_correction_refresh_runs"
                                  " where id = %s", (run,)).fetchone()
    assert done["checked_albums"] == 2 and done["completed_at"] is not None, "the outside mark counts nothing"
    shown = repository.settings()
    assert shown["refresh_total"] is None and shown["refresh_checked"] is None


def test_an_owners_change_is_not_held_up_by_a_refresh_working_through_marks(monkeypatch):
    # Every album marked 100 times over and changed anew for each batch: the refresh compares throughout, and each
    # decision made meanwhile, which needs the same lock, answers within an interactive change's 1000 ms.
    import threading
    import time

    from music_app.services import foreground_requests
    from music_app.services import musicbrainz_corrections_postgres as store

    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    repository = MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("insert into library.musicbrainz_correction_refresh_marks (album_id)"
                           " select albums.id from generate_series(1, 100), library.local_albums albums")
    refresh_albums, batches = MusicBrainzCorrectionsPostgresRepository._refresh_albums, []

    def compared(self, connection, album_ids, now):
        batches.append(len(album_ids))
        # An album is compared once for all its marks: these stand for as many further albums.
        if len(batches) < 40:
            connection.execute("insert into library.musicbrainz_correction_refresh_marks (album_id)"
                               " select unnest(%s::bigint[]) from generate_series(1, 10)", (album_ids,))
        connection.execute("update library.local_album_musicbrainz_corrections set signature = 'changed'")
        time.sleep(0.022 * store.REFRESH_BATCH_MARKS)  # as many albums of a real library
        return refresh_albums(self, connection, album_ids, now)

    monkeypatch.setattr(MusicBrainzCorrectionsPostgresRepository, "_refresh_albums", compared)
    worker = threading.Thread(target=repository.refresh)
    worker.start()
    try:
        while not batches:
            time.sleep(0.005)
        waited = []
        for _ in range(5):
            started = time.perf_counter()
            with foreground_requests.foreground_request():
                repository.clear_applied(actor_account_id=None, observed_at=NOW)
            waited.append(time.perf_counter() - started)
            assert worker.is_alive(), "the marks were still being worked through"
    finally:
        worker.join()
    assert max(waited) < 1.0


def test_an_album_with_more_marks_than_a_batch_is_compared_once(monkeypatch):
    from music_app.services import musicbrainz_corrections_postgres as store

    setup_url, repository, _ids = _corrections(monkeypatch)
    repository.refresh(observed_at=NOW)
    many = store.REFRESH_BATCH_MARKS * 3
    with isolatedPostgres._connect(setup_url) as connection:
        ids = {row["album_key"]: row["id"] for row in connection.execute(
            "select album_key, id from library.local_albums where album_key in ('rel-cedar', 'rel-harbor')").fetchall()}
        connection.execute("insert into library.musicbrainz_correction_refresh_marks (album_id)"
                           " select unnest(%s::bigint[]) from generate_series(1, %s)", (sorted(ids.values()), many))
    refresh_albums, batches = MusicBrainzCorrectionsPostgresRepository._refresh_albums, []
    monkeypatch.setattr(MusicBrainzCorrectionsPostgresRepository, "_refresh_albums",
                        lambda self, connection, album_ids, now: batches.append(list(album_ids))
                        or refresh_albums(self, connection, album_ids, now))

    repository.refresh(observed_at=NOW)

    assert batches == [sorted(ids.values())]
    with isolatedPostgres._connect(setup_url) as connection:
        assert connection.execute(
            "select count(*) as n from library.musicbrainz_correction_refresh_marks").fetchone()["n"] == 0


def _album_rows(repository, album_key):
    return [row[:3] for row in _rows(repository, album_key) if row[0] == "album"]


def test_g10_deciding_the_other_half_of_a_split_album_drops_the_first_halfs_disc_title(monkeypatch):
    # The disc title waits on a sibling decision (0436's marks): the sibling is in the signature, so the marked
    # album is compared again and its disc-title row goes.
    setup_url, repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _store_group(connection)
        _store_release(connection, RELEASE, "Amber Cedar", _credit("Amberline"),
                       [{**_medium(1, ("one", "Amberline")), "title": "Verse"},
                        {**_medium(2, ("two", "Amberline")), "title": "Chorus"}])
        # Titled neither as the release nor as its disc.
        connection.execute("update library.local_albums set title = 'Cedar Songs' where album_key = 'rel-cedar'")
        _decide(connection, "rel-cedar", disc_position=1)
    repository = MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    repository.refresh(observed_at=NOW)
    assert [proposed for _field, _current, proposed in _album_rows(repository, "rel-cedar")] == ["Verse"]

    with isolatedPostgres._connect(setup_url) as connection:
        _decide(connection, "rel-harbor", disc_position=2)
    repository.refresh(observed_at=NOW)
    assert "Verse" not in [proposed for _field, _current, proposed in _album_rows(repository, "rel-cedar")]


def test_g10_matching_the_album_artist_later_marks_its_albums_and_compares_them_again(monkeypatch):
    # The other-name rule reads the album artist's MusicBrainz artist: a new or changed match, or a per-album
    # identity, marks the albums it names (0455), and the artist's MBID is in their signature.
    setup_url, repository, _ids = _corrections(monkeypatch)
    repository.refresh(observed_at=NOW)
    artist = "00000000-0000-4000-8000-0000000000a7"
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at)"
                           " values (%s, 'Amberline', %s)", (artist, NOW))
        artist_id = connection.execute("select artist_id from library.local_albums where album_key = 'rel-cedar'"
                                       ).fetchone()["artist_id"]
        connection.execute("delete from library.local_artist_musicbrainz_matches where local_artist_id = %s",
                           (artist_id,))
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute(
            "insert into library.local_artist_musicbrainz_matches (library_id, local_artist_id, artist_mbid, state,"
            " decision_source, evidence_summary) select library_id, id, %s, 'matched', 'automatic', 'fixture'"
            " from library.local_artists where id = %s", (artist, artist_id))
        assert "rel-cedar" in _marked(connection)
    assert repository.refresh(observed_at=NOW) >= 1  # its signature moved: compared again

    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute(
            "insert into library.local_album_artist_identities (library_id, album_key, artist_mbid, matcher_version)"
            " select library_id, album_key, %s, 1 from library.local_albums where album_key = 'rel-harbor'",
            (artist,))
        assert _marked(connection) == {"rel-harbor"}
        # An unchanged write marks nothing.
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute("update library.local_album_artist_identities set artist_mbid = artist_mbid"
                           " where album_key = 'rel-harbor'")
        assert _marked(connection) == set()


def _harbor_album(monkeypatch):
    """The decided album 'rel-cedar' on a root of its own: its first file in the folder 'Shared Album', the others in
    'Amber Cedar', each folder with a stored count."""
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        tracks = connection.execute(
            "select tracks.id, tracks.title, tracks.library_id, tracks.album_id, tracks.artist_id,"
            " albums.title as album from library.local_tracks tracks"
            " join library.local_albums albums on albums.id = tracks.album_id"
            " where albums.album_key = 'rel-cedar' order by tracks.track_number").fetchall()
        _store_release(connection, RELEASE, tracks[0]["album"], _credit("Robin Example"),
                       [_medium(1, *((track["title"], "Robin Example") for track in tracks))])
        _decide(connection, "rel-cedar")
        library_id = tracks[0]["library_id"]
        root_id = connection.execute(
            "insert into library.library_roots (library_id, root_path, root_kind, is_active)"
            " values (%s, 'C:\\fixture\\Harbor', 'main_library', true) returning id", (library_id,)).fetchone()["id"]
        for index, track in enumerate(tracks, start=1):
            folder = "Shared Album" if index == 1 else "Amber Cedar"
            connection.execute(
                "insert into library.local_track_files (track_id, library_root_id, private_path, metadata)"
                " values (%s, %s, %s, '{}'::jsonb)", (track["id"], root_id, f"C:\\fixture\\Harbor\\{folder}\\{index:02}.mp3"))
        for folder, count in (("c:/fixture/harbor/shared album", 11), ("c:/fixture/harbor/amber cedar", len(tracks) - 1)):
            connection.execute(
                "insert into library.local_folder_file_counts (library_id, folder_key, audio_file_count,"
                " other_file_count, counted_at) values (%s, %s, %s, 0, %s)", (library_id, folder, count, NOW))
    return setup_url, tracks, root_id


def _marked_albums(connection):
    return {row["album_key"] for row in connection.execute(
        "select albums.album_key from library.musicbrainz_correction_refresh_marks marks"
        " join library.local_albums albums on albums.id = marks.album_id").fetchall()}


def test_a_stale_files_folder_count_marks_nothing_until_the_file_is_back(monkeypatch):
    # 0470: a stale file is a missing one, so its folder's count means nothing to its album; the file's return
    # (its stale flag cleared) marks the album, and the next refresh reads the folder again.
    setup_url, tracks, _root_id = _harbor_album(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute("update library.local_track_files set metadata = '{\"scan_cache\": {\"stale\": true}}'"
                           " where track_id = %s", (tracks[0]["id"],))
        assert "rel-cedar" not in _marked_albums(connection), "a file going stale marked its album"
        connection.execute("update library.local_folder_file_counts set audio_file_count = 12"
                           " where folder_key = 'c:/fixture/harbor/shared album'")
        assert "rel-cedar" not in _marked_albums(connection), "a stale file's folder count marked its album"

        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute("update library.local_track_files set metadata = '{\"scan_cache\": {\"stale\": false}}'"
                           " where track_id = %s", (tracks[0]["id"],))
        assert "rel-cedar" in _marked_albums(connection), "the file's return did not mark its album"

        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute("update library.local_track_files set metadata = '{\"scan_cache\": {\"stale\": false},"
                           " \"other\": 1}' where track_id = %s", (tracks[0]["id"],))
        assert "rel-cedar" not in _marked_albums(connection), "a metadata write that changes no flag marked the album"


@pytest.mark.parametrize("analysed", [False, True], ids=["never-analysed", "analysed"])
def test_a_folder_count_change_reads_its_folders_files_through_the_physical_parent_index(monkeypatch, analysed):
    # 0470: the count trigger reads the library's roots, then each root's files of the folder by 0088's
    # physical-parent index, beside a dense folder of 3,000 other files: no scan of the library's files.
    setup_url, tracks, root_id = _harbor_album(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        other = connection.execute(
            "select id, artist_id from library.local_albums where album_key <> 'rel-cedar' order by id limit 1").fetchone()
        connection.execute("""
            with added as (
              insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number, track_number)
              select %(library_id)s, %(album_id)s, %(artist_id)s, 'dense-' || n, 'Dense ' || n, 1, n
              from generate_series(1, 3000) n returning id, track_number)
            insert into library.local_track_files (track_id, library_root_id, private_path, metadata)
            select id, %(root_id)s, 'C:\\fixture\\Harbor\\Dense\\' || track_number || '.mp3', '{}'::jsonb from added""",
            {"library_id": tracks[0]["library_id"], "album_id": other["id"], "artist_id": other["artist_id"],
             "root_id": root_id})
        if analysed:
            connection.execute("analyze library.local_track_files, library.local_tracks, library.library_roots")
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute("update library.local_folder_file_counts set audio_file_count = 12"
                           " where folder_key = 'c:/fixture/harbor/shared album'")
        scans = connection.execute(
            "select coalesce(sum(seq_scan), 0) as seq_scans from pg_stat_xact_user_tables"
            " where schemaname = 'library' and relname = 'local_track_files'").fetchone()
        index_scans = connection.execute(
            "select pg_stat_get_xact_numscans('library.local_track_files_active_physical_parent_idx'::regclass)"
            " as scans").fetchone()
        assert "rel-cedar" in _marked_albums(connection), "the count change did not mark the album with a file there"
    assert scans["seq_scans"] == 0, "the count trigger scanned the library's files"
    assert index_scans["scans"] >= 1, "the count trigger did not read through 0088's physical-parent index"


def test_a_change_on_an_untagged_copy_shows_on_that_copy_and_undo_clears_that_copy_alone(monkeypatch):
    # rel-cedar's first song is held twice: disc 1, and an untagged copy whose title differs in its own way.
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
            " track_number, metadata) select library_id, album_id, artist_id, 'rel-cedar-copy', 'DON''T WANDER', null, 1,"
            " '{}'::jsonb from library.local_tracks where track_key = 'rel-cedar-1'")
        ids = {row["track_key"]: row["id"] for row in connection.execute(
            "select track_key, id from library.local_tracks where track_key like 'rel-cedar-%'").fetchall()}
        # The pairing as the matcher stores it: each file at its own place.
        connection.execute(
            "update library.local_album_musicbrainz_releases set track_pairing = %s where album_key = 'rel-cedar'",
            (json.dumps([{"disc_number": disc, "track_number": number, "release_disc": 1, "release_position": number,
                          "joined": False, "length_delta_s": None, "local_track_id": ids[key]}
                         for disc, number, key in ((1, 1, "rel-cedar-1"), (1, 2, "rel-cedar-2"), (0, 1, "rel-cedar-copy"))]),))
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    repository.refresh(observed_at=NOW)
    titles = lambda: {key: shown[0] for key, shown in _shown_on_tracks(setup_url, "rel-cedar-1", "rel-cedar-copy").items()}
    assert titles() == {"rel-cedar-1": "Don’t Wander", "rel-cedar-copy": "Don’t Wander"}

    copy = {"album_key": "rel-cedar", "field": "title", "disc_number": 0, "track_number": 1,
            "current_value": "DON'T WANDER", "proposed_value": "Don’t Wander"}
    assert service.decide_rows(action="undo", section="applied", rows=[copy], actor_account_id=None) == 1
    assert titles() == {"rel-cedar-1": "Don’t Wander", "rel-cedar-copy": None}
