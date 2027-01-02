"""Where an edition's own songs stand (0765), on real isolated PostgreSQL: stored with the matcher's decision and with
one made by hand, and read once for an album that shows an edition."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from music_app.services import musicbrainz_release_identity as identity
from music_app.services.library_browse_postgres import _album_musicbrainz_detail, _album_release_pages, _apply_disc_names
from music_app.services.musicbrainz_album_info import verify_reference
from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_album_info import (
    GROUP as INFO_GROUP, LOCAL, RELEASE as INFO_RELEASE, TITLES, Client, _group as _info_group, _release as _info_release)
from tests.py.test_musicbrainz_album_info_postgres import _verified, album  # noqa: F401 (fixture)
from tests.py.test_musicbrainz_artist_migration_postgres import _dedicated_database_urls_or_skip
from tests.py.test_musicbrainz_release_identity_postgres import (
    GROUP, NOW, RELEASE, FakeResolverClient, MusicBrainzAlbumReleaseProcessor, _outcome, _seed)

MIGRATION = next((Path(__file__).resolve().parents[2] / "migrations" / "postgres").glob("0765_*.sql"))
SECOND = "00000000-0000-4000-8000-0000000000b7"
PAIRED = [{"disc_number": 1, "track_number": number, "release_disc": 1, "release_position": number} for number in (1, 2)]


def _listed(mbid, *songs):
    return {"release_mbid": mbid, "title": "Amber Cedar", "artist_credit": [],
            "tracks": {f"1:{number}": [None, song] for number, song in enumerate(songs, 1)}}


def _stored(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        return {row["album_key"]: (row["edition_placement"], row["edition_own_tracks"]) for row in connection.execute(
            "select album_key, edition_placement, edition_own_tracks from library.local_album_musicbrainz_releases"
            " where state = 'release'").fetchall()}


@pytest.mark.parametrize(("edition", "expected"), [
    ({"placement": "after", "own_tracks": [(1, 2)]}, ("after", [[1, 2]])),
    ({"placement": None, "own_tracks": []}, (None, [])),
])
def test_a_decision_stores_its_placement_and_a_new_one_replaces_it(monkeypatch, edition, expected):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    editions = [{"placement": "inside", "own_tracks": [(1, 1)]}, edition]

    def outcome(context, client):
        found = _outcome(context)
        found["albums"][0]["edition"].update(editions.pop(0))
        return found

    monkeypatch.setattr(identity, "resolve_album_releases", outcome)
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    for wanted in (("inside", [[1, 1]]), expected):
        repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
        processor.process_next(worker_id="w")
        assert _stored(setup_url) == {"rel-cedar": wanted}


def _match(connection, album_key, group, release, *, quality="order_exact"):
    connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                       " values (%s, 'Amber Cedar', %s) on conflict do nothing", (group, NOW))
    connection.execute("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit,"
                       " media, refreshed_at) values (%s, %s, 'Amber Cedar', '[]'::jsonb, '[]'::jsonb, %s)"
                       " on conflict do nothing", (release, group, NOW))
    connection.execute(
        "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
        " release_mbid, signals, decision_source, matcher_version, observed_at, match_quality, track_pairing,"
        " track_order_differs) select library_id, album_key, 'release', %s, %s, '{track_list}', 'automatic', 14, %s, %s,"
        " %s::jsonb, %s"
        " from library.local_albums where album_key = %s", (group, release, NOW, quality, json.dumps(PAIRED),
                                                            quality in ("reordered", "ambiguous"), album_key))


def _editions(connection, group, *releases):
    connection.execute("insert into integration.musicbrainz_release_group_editions (release_group_mbid, releases,"
                       " refreshed_at) values (%s, %s::jsonb, %s)", (group, json.dumps(releases), NOW))


class _Client:
    def __init__(self, *answers):
        self.asked, self.answers = [], list(answers)

    def release_group_editions(self, mbid):
        self.asked.append(mbid)
        return self.answers.pop(0)


def _browsed(mbid, date, *songs):
    return {"id": mbid, "title": "Amber Cedar", "date": date, "status": "Official", "disambiguation": None,
            "artist_credit": [], "media": [{"position": 1, "tracks": [
                {"position": number, "title": song, "recording_id": None} for number, song in enumerate(songs, 1)]}]}


OTHER = "00000000-0000-4000-8000-0000000000d9"
SECOND_RELEASE = "00000000-0000-4000-8000-0000000000c7"


@pytest.fixture
def waiting(monkeypatch):
    """rel-cedar's group has one list of songs, rel-harbor's and rel-else's two; no album shows an edition."""
    setup_url, repository, _ids, _albums = _seed(monkeypatch)
    _setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _match(connection, "rel-cedar", GROUP, RELEASE)
        _match(connection, "rel-harbor", SECOND, SECOND_RELEASE)
        _match(connection, "rel-else", SECOND, SECOND_RELEASE, quality="ambiguous")
        _editions(connection, GROUP, _listed(RELEASE, "Song 1", "Song 2"), _listed(OTHER, "Song 1", "Song 2"))
        _editions(connection, SECOND, _listed(SECOND_RELEASE, "Song 1", "Song 2"), _listed(OTHER, "Song 1"))
    corrections = MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url}, connect=isolatedPostgres._connect, on_change=lambda *_args: None)

    class Waiting:
        pass

    waiting = Waiting()
    waiting.url, waiting.repository, waiting.corrections = setup_url, repository, corrections

    def run(sql, *parameters):
        with isolatedPostgres._connect(setup_url) as connection:
            cursor = connection.execute(sql, parameters)
            return cursor.fetchall() if cursor.description else []

    waiting.run = run
    waiting.tag = lambda edition, *keys: run(
        "update library.local_albums set metadata = metadata || %s::jsonb where album_key = any(%s)",
        json.dumps({"edition": edition}), list(keys))
    waiting.due = lambda: [row["album_key"] for row in run(
        "select album_key from library.local_album_musicbrainz_releases where edition_read_due order by album_key")]
    corrections.refresh(observed_at=NOW)
    return waiting


def _answer():
    return {"classification": "complete", "releases": [
        _browsed(SECOND_RELEASE, "2004", "Song 1", "Song 2"), _browsed(OTHER, "1993", "Song 1")]}


def test_an_album_without_an_edition_sends_no_request_and_one_that_gets_its_edition_is_read_once(waiting):
    nothing = _Client()
    assert waiting.due() == [] and identity.read_due_editions(waiting.repository, nothing) is None
    assert nothing.asked == [] and all(stored == (None, []) for stored in _stored(waiting.url).values())

    waiting.tag("Deluxe Edition", "rel-cedar", "rel-harbor", "rel-else")
    waiting.corrections.refresh(observed_at=NOW)
    assert waiting.due() == ["rel-cedar", "rel-harbor"], "an ambiguous match has no order to judge"
    marks = "select count(*) as n from library.musicbrainz_correction_refresh_marks"
    before = waiting.run(marks)

    client = _Client({"classification": "timeout"})
    assert identity.read_due_editions(waiting.repository, client) == {"groups": 1, "left": 1}
    assert client.asked == [SECOND], "one list of songs needs no request"
    client = _Client(_answer())
    assert identity.read_due_editions(waiting.repository, client) == {"groups": 1, "left": 0}
    assert _stored(waiting.url) == {"rel-cedar": ("none", []), "rel-harbor": ("after", [[1, 2]]), "rel-else": (None, [])}
    assert waiting.run(marks) == before, "a placement compares no album again"

    waiting.tag("2011 Remaster", "rel-harbor")
    waiting.corrections.refresh(observed_at=NOW)
    assert waiting.due() == [] and identity.read_due_editions(waiting.repository, nothing) is None


def test_a_group_that_answers_nothing_is_read_again_only_for_another_release(waiting):
    waiting.tag("Deluxe Edition", "rel-harbor")
    waiting.corrections.refresh(observed_at=NOW)
    assert identity.read_due_editions(waiting.repository, _Client({"classification": "not_found"})) == {
        "groups": 1, "left": 0}
    waiting.tag("Expanded Edition", "rel-harbor")
    waiting.corrections.refresh(observed_at=NOW)
    assert waiting.due() == []
    waiting.run("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit, media,"
                " refreshed_at) values (%s, %s, 'Amber Cedar', '[]'::jsonb, '[]'::jsonb, %s)", OTHER, SECOND, NOW)
    waiting.run("update library.local_album_musicbrainz_releases set release_mbid = %s where album_key = 'rel-harbor'", OTHER)
    waiting.corrections.refresh(observed_at=NOW)
    assert waiting.due() == ["rel-harbor"]
    waiting.tag("", "rel-harbor")
    waiting.corrections.refresh(observed_at=NOW)
    assert waiting.due() == [], "nothing is read for an edition that is gone"


def test_an_edition_a_correction_shows_is_read_and_the_migration_marks_what_shows_one_already(waiting):
    # The title names the edition; the comparison (as after 0760) moves it to the tag, shown before any file is written.
    waiting.run("update library.local_albums set title = 'Harbor Field (Deluxe Edition)' where album_key = 'rel-harbor'")
    waiting.run("update integration.musicbrainz_releases set title = 'Harbor Field' where mbid = %s", SECOND_RELEASE)
    waiting.corrections.refresh(observed_at=NOW)
    [shown] = waiting.run("select corrected_edition from library.local_albums where album_key = 'rel-harbor'")
    assert (shown["corrected_edition"], waiting.due()) == ("Deluxe Edition", ["rel-harbor"])

    waiting.tag("Deluxe Edition", "rel-cedar")
    waiting.run("update library.local_album_musicbrainz_releases set edition_read_due = false")
    with isolatedPostgres._connect(waiting.url) as connection:
        connection.execute(MIGRATION.read_text(encoding="utf-8"))
    assert waiting.due() == ["rel-cedar", "rel-harbor"]


@pytest.mark.parametrize(("placement", "own"), [("after", [[1, 2]]), ("inside", None), (None, None)])
def test_album_details_reads_the_own_songs_only_where_they_follow_the_main_ones(monkeypatch, placement, own):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _match(connection, "rel-cedar", GROUP, RELEASE)
        connection.execute("update library.local_album_musicbrainz_releases set edition_placement = %s,"
                           " edition_own_tracks = '[[1, 2]]'::jsonb where album_key = 'rel-cedar'", (placement,))
        [album_row] = connection.execute("select id from library.local_albums where album_key = 'rel-cedar'").fetchall()
        pages = _album_musicbrainz_detail(connection, album_row["id"])["pages"]
        assert (pages["edition_own_tracks"], pages["release_mbid"]) == (own, RELEASE)


def test_a_placement_is_kept_only_on_the_release_it_was_read_for(waiting):
    waiting.tag("Deluxe Edition", "rel-cedar")
    waiting.corrections.refresh(observed_at=NOW)
    [group] = waiting.repository.due_editions(limit=20)
    assert (group["release_group_mbid"], [album["album_key"] for album in group["albums"]]) == (GROUP, ["rel-cedar"])
    assert waiting.repository.store_read_editions([{
        "album_key": "rel-cedar", "release_mbid": SECOND, "placement": "after", "own_tracks": [[1, 2]]}]) == 1
    assert _stored(waiting.url)["rel-cedar"] == (None, [])


def test_a_release_chosen_by_hand_is_placed_from_the_stored_releases(album):  # noqa: F811
    titles = [track["title"] for track in _verified()["release"]["media"][0]["tracks"]]
    placed = "select edition_placement, edition_own_tracks from library.local_album_musicbrainz_releases"
    assert album["save"](_verified()) == "saved"
    assert [tuple(row.values()) for row in album["rows"](placed)] == [(None, [])], "no stored release: not known"

    assert album["save"](None, at=NOW) == "saved"
    listed = json.dumps([_listed(INFO_RELEASE, *titles)]).replace("'", "''")
    album["rows"]("insert into integration.musicbrainz_release_group_editions (release_group_mbid, releases, refreshed_at)"
                  f" values ('{INFO_GROUP}', '{listed}'::jsonb, now()) returning release_group_mbid")
    assert album["save"](_verified(), at=NOW) == "saved"
    assert [tuple(row.values()) for row in album["rows"](placed)] == [("none", [])]

    album["rows"]("delete from integration.musicbrainz_release_group_editions returning release_group_mbid")
    assert album["save"](_verified(), at=NOW) == "unchanged"
    assert [tuple(row.values()) for row in album["rows"](placed)] == [("none", [])], "the same choice writes nothing"

    # The matcher's own choice, placed by a read of the group, then confirmed by hand.
    album["rows"]("update library.local_album_musicbrainz_releases set decision_source = 'automatic',"
                  " decided_by_account_id = null, decided_at = null returning album_key")
    assert album["save"](_verified(), at=NOW) == "saved"
    assert [tuple(row.values()) for row in album["rows"](placed.replace("edition_own_tracks", "edition_read_due"))] == [
        (None, True)], "lost, so read again"


def test_an_edition_chosen_by_hand_places_its_bonus_song_apart_on_the_album_page(album):  # noqa: F811
    bonus = {"disc_number": 1, "track_number": 4, "title": "Low Water", "duration_seconds": 204}
    album["rows"]("insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
                  " track_number, duration_seconds, metadata)"
                  f" values ({album['library_id']}, {album['album_id']}, {album['artist_id']}, 'info-4', 'Low Water', 1, 4,"
                  " 204, '{}'::jsonb) returning id")
    deluxe = {"release_mbid": INFO_RELEASE, "title": "Harbour Lights (Deluxe Edition)", "artist_credit": [],
              "tracks": {f"1:{number}": [None, song] for number, song in enumerate([*TITLES, "Low Water"], 1)}}
    listed = json.dumps([deluxe, _listed(SECOND, *TITLES)]).replace("'", "''")
    album["rows"]("insert into integration.musicbrainz_release_group_editions (release_group_mbid, releases, refreshed_at)"
                  f" values ('{INFO_GROUP}', '{listed}'::jsonb, now()) returning release_group_mbid")
    client = Client(groups={INFO_GROUP: _info_group()},
                    releases={INFO_RELEASE: _info_release(titles=[*TITLES, "Low Water"])})
    verified = verify_reference(INFO_RELEASE, client=client,
                                album={"title": "Harbour Lights", "year": None, "tracks": [*LOCAL, bonus]})

    assert album["save"](verified) == "saved"

    assert _stored(album["setup_url"]) == {"info-album": ("after", [[1, 4]])}
    with isolatedPostgres._connect(album["setup_url"]) as connection:
        pages = _album_musicbrainz_detail(connection, album["album_id"])["pages"]
    assert (pages["edition_own_tracks"], pages["release_mbid"]) == ([[1, 4]], INFO_RELEASE)


def test_a_release_confirmed_by_hand_names_the_cd_of_each_song_by_its_stored_pairing(album):  # noqa: F811
    """The album holds the first of the release's two CDs. Its rows are named by the pairing the save stores: with none
    stored, three songs on one disc fall on no CD of a release of five."""
    second = {"position": 2, "track_count": 2, "tracks": [
        {"position": index, "title": title, "length": 250000} for index, title in enumerate(["Low Water", "Slack Tide"], 1)]}
    both = {**_info_release(), "media": [*_info_release()["media"], second]}
    client = Client(groups={INFO_GROUP: _info_group()}, releases={INFO_RELEASE: both})
    assert album["save"](_verified(client)) == "saved"
    # The matcher's own choice with the release's CD names, then confirmed by hand: the names stay with the release.
    album["rows"]("update library.local_album_musicbrainz_releases set decision_source = 'automatic',"
                  " decided_by_account_id = null, decided_at = null, track_pairing = '[]'::jsonb,"
                  " disc_names = '[{\"position\": 1, \"name\": \"Verse\"}, {\"position\": 2, \"name\": \"Chorus\"}]'::jsonb"
                  " returning album_key")
    assert album["save"](_verified(client), at=NOW) == "saved"

    with isolatedPostgres._connect(album["setup_url"]) as connection:
        _sections, _links, discs = _album_release_pages(connection, album["album_id"])
    assert [(item["position"], item["name"]) for item in discs["disc_names"]] == [(1, "Verse"), (2, "Chorus")]
    page = {"track_rows": [{"disc_number": track["disc_number"], "track_number": track["track_number"]} for track in LOCAL]}
    _apply_disc_names(page, discs["disc_names"], discs["pairing"], discs["media_counts"])
    assert [(row.get("release_disc"), row.get("disc_name")) for row in page["track_rows"]] == [(1, "Verse")] * 3


def test_waiting_editions_are_read_by_key(waiting):
    from music_app.services.musicbrainz_release_identity_postgres import _DUE_EDITIONS, _EDITIONS_LEFT

    with isolatedPostgres._connect(waiting.url) as connection, connection.transaction(force_rollback=True):
        # In a table of a few rows every index costs the same: 3,000 more matched albums, none of them waiting.
        for table in ("local_albums", "local_album_musicbrainz_releases"):
            connection.execute(f"alter table library.{table} disable trigger user")
        connection.execute("insert into library.local_albums (library_id, artist_id, album_key, title, metadata)"
                           " select library_id, artist_id, 'more-' || number, 'More ' || number, '{}'::jsonb"
                           " from library.local_albums, generate_series(1, 3000) number where album_key = 'rel-cedar'")
        connection.execute("insert into library.local_album_musicbrainz_releases (library_id, album_key, state,"
                           " release_group_mbid, release_mbid, decision_source, matcher_version, observed_at)"
                           " select library_id, 'more-' || number, state, release_group_mbid, release_mbid,"
                           " decision_source, matcher_version, observed_at from library.local_album_musicbrainz_releases,"
                           " generate_series(1, 3000) number where album_key = 'rel-cedar'")
        connection.execute("analyze library.local_album_musicbrainz_releases")
        plans = [json.dumps(connection.execute("explain (format json) " + sql, {"limit": 20}).fetchone()["QUERY PLAN"])
                 for sql in (_DUE_EDITIONS, _EDITIONS_LEFT)]
    assert all("local_album_musicbrainz_releases_edition_read_idx" in plan for plan in plans)
