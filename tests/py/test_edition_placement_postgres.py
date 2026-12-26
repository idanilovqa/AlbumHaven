"""Where an edition's own songs stand (0765), on real isolated PostgreSQL: stored with the matcher's decision and with
one made by hand, and given once to albums matched before."""
from __future__ import annotations

import json

import pytest

from music_app.services import musicbrainz_release_identity as identity
from music_app.services.library_browse_postgres import _album_musicbrainz_detail
from music_app.services.musicbrainz_enrichment_postgres import _transaction
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_album_info import GROUP as INFO_GROUP, RELEASE as INFO_RELEASE
from tests.py.test_musicbrainz_album_info_postgres import _verified, album  # noqa: F401 (fixture)
from tests.py.test_musicbrainz_release_identity_postgres import (
    GROUP, NOW, RELEASE, FakeResolverClient, MusicBrainzAlbumReleaseProcessor, _outcome, _seed)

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


def test_albums_matched_before_are_placed_once_and_a_group_is_browsed_only_where_its_dates_matter(monkeypatch):
    setup_url, repository, _ids, _albums = _seed(monkeypatch)
    other = "00000000-0000-4000-8000-0000000000d9"
    second_release = "00000000-0000-4000-8000-0000000000c7"
    with isolatedPostgres._connect(setup_url) as connection:
        _match(connection, "rel-cedar", GROUP, RELEASE)
        _match(connection, "rel-harbor", SECOND, second_release)
        _match(connection, "rel-else", SECOND, second_release, quality="ambiguous")
        # Every release of the first group has the same songs; of the second, one lacks a song.
        _editions(connection, GROUP, _listed(RELEASE, "Song 1", "Song 2"), _listed(other, "Song 1", "Song 2"))
        _editions(connection, SECOND, _listed(second_release, "Song 1", "Song 2"), _listed(other, "Song 1"))
        connection.commit()
        marks = connection.execute("select count(*) as n from library.musicbrainz_correction_refresh_marks").fetchone()["n"]

    client = _Client({"classification": "timeout"})
    assert identity.backfill_edition_placement(repository, client, observed_at=NOW) == {
        "checked": 1, "total": 2, "completed": False}
    assert client.asked == [SECOND]
    assert _stored(setup_url) == {"rel-cedar": ("none", []), "rel-harbor": (None, []), "rel-else": (None, [])}

    client = _Client({"classification": "complete", "releases": [
        _browsed(second_release, "2004", "Song 1", "Song 2"), _browsed(other, "1993", "Song 1")]})
    assert identity.backfill_edition_placement(repository, client, observed_at=NOW) == {
        "checked": 2, "total": 2, "completed": True}
    assert _stored(setup_url) == {"rel-cedar": ("none", []), "rel-harbor": ("after", [[1, 2]]), "rel-else": (None, [])}
    assert identity.backfill_edition_placement(repository, client, observed_at=NOW) is None, "the marker ends it"
    with isolatedPostgres._connect(setup_url) as connection:
        assert connection.execute("select count(*) as n from library.musicbrainz_correction_refresh_marks"
                                  ).fetchone()["n"] == marks, "a placement compares no album again"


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


def test_a_placement_is_kept_only_on_the_release_it_was_made_for(monkeypatch):
    setup_url, repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _match(connection, "rel-cedar", GROUP, RELEASE)
    batch = repository.edition_placement_batch(limit=20, observed_at=NOW)
    assert [(group["release_group_mbid"], group["releases"], [album["album_key"] for album in group["albums"]])
            for group in batch["groups"]] == [(GROUP, [], ["rel-cedar"])]
    repository.finish_edition_placement_batch(
        library_id=batch["library_id"], checked=1, after=GROUP, completed=True, observed_at=NOW,
        placements=[{"album_key": "rel-cedar", "release_mbid": SECOND, "placement": "after", "own_tracks": [[1, 2]]}])
    assert _stored(setup_url) == {"rel-cedar": (None, [])}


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


def test_the_batch_is_read_by_key(monkeypatch):
    from music_app.services.musicbrainz_release_identity_postgres import _PLACEMENT_BATCH

    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection, _transaction(connection):
        library_id = connection.execute("select library_id from library.local_albums limit 1").fetchone()["library_id"]
        connection.execute("set local enable_seqscan = off")  # Shows a missing index whatever the table's size.
        plan = connection.execute("explain (format json) " + _PLACEMENT_BATCH,
                                  {"library_id": library_id, "after": None, "limit": 20}).fetchone()["QUERY PLAN"]
    assert "Seq Scan" not in json.dumps(plan)
