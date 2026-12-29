"""One folder of an album can hold songs of two sets: its own extras beside the songs of a joined bonus album, two
joined albums' songs, or a joined album's songs beside a second edition. Each set is stored and shown, whatever folder
it shares: through the matching worker, on a real Postgres database."""
from __future__ import annotations

import json

import pytest

from music_app.services import musicbrainz_release_identity as identity
from music_app.services.album_local_extras import album_leftovers
from music_app.services.library_browse_postgres import _album_release_pages
from music_app.services.musicbrainz_release_identity import MusicBrainzAlbumReleaseProcessor
from music_app.services.musicbrainz_track_order import pair_tracks
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_release_identity_postgres import (
    GROUP, NOW, RELEASE, FakeResolverClient, _add_file, _album_labels, _music_root, _seed)

ARCADE = "00000000-0000-4000-8000-0000000000d1"
HARBOUR = "00000000-0000-4000-8000-0000000000d2"
MAIN = ["Song 1", "Song 2"]
EXTRAS = "Amberline/Amber Cedar/Extras"
BONUS = "BONUS FROM ANOTHER EDITION"


class Client(FakeResolverClient):
    """MusicBrainz knows none of the songs by themselves, and no other edition of the group."""

    def get_json(self, *_args, **_kwargs):
        raise AssertionError("nothing else is asked for")

    def search_recordings(self, *_args, **_kwargs):
        return {"classification": "complete", "recordings": []}

    def release_group_editions(self, *_args, **_kwargs):
        return {"classification": "complete", "releases": []}


def _release(mbid, titles):
    return {"id": mbid, "title": "Amber Cedar", "release_group_id": GROUP, "artist_credit": [], "media": [
        {"position": 1, "tracks": [{"position": place, "title": title, "length": 200000}
                                   for place, title in enumerate(titles, 1)]}]}


def _decided(_context, albums, _mirror):
    """The matching stands in: Amber Cedar is the release of its first two songs; what else it holds is left over."""
    results = []
    for album in albums:
        if album["title"] != "Amber Cedar":
            results.append({"local_album_id": album["id"], "local_title": album["title"], "state": "unresolved",
                            "release_group_mbid": None, "release_mbid": None, "disc_position": None, "signals": [],
                            "diagnostic": "tracks_differ"})
            continue
        main, aside = identity.editions_by_folder(album)
        results.append({"local_album_id": album["id"], "local_title": album["title"], "state": "release",
                        "title_agreement": "exact", "local_track_count": len(album["tracks"]),
                        "release_group_mbid": GROUP, "release_mbid": RELEASE, "disc_position": None,
                        "signals": ["track_list"], "diagnostic": None,
                        "edition": identity._edition_fields(pair_tracks(main["tracks"], _release(RELEASE, MAIN)),
                                                            main["tracks"], _release(RELEASE, MAIN)),
                        **({"editions_aside": aside} if aside else {})})
    return {"classification": "complete", "albums": results,
            "release_groups": {GROUP: {"id": GROUP, "title": "Amber Cedar", "primary_type": "Album",
                                       "secondary_types": [], "first_release_date": "1993", "genres": [], "tags": []}},
            "releases": {RELEASE: _release(RELEASE, MAIN)}}


@pytest.fixture
def matched(monkeypatch):
    """``matched(songs, joined)``: the album holds its two songs and ``songs`` (title: number) in one folder more, of
    which ``joined`` names each join's edition and titles; matched, its stored sets and its page are given."""
    setup_url, repository, ids, albums = _seed(monkeypatch)
    monkeypatch.setattr(identity, "_resolve", _decided)
    monkeypatch.setattr(identity, "identify_by_disc_toc", lambda album, _client: album)

    def run(songs, joined):
        with isolatedPostgres._connect(setup_url) as connection:
            library_id = connection.execute("select library_id from library.local_albums where id = %s",
                                            (albums["cedar"],)).fetchone()["library_id"]
            root = _music_root(connection, library_id)
            for number in (1, 2):
                _add_file(connection, root, f"rel-cedar-{number}", f"/music-root/Amberline/Amber Cedar/{number:02d}.flac")
            titles = {}
            for place, (title, number) in enumerate(songs.items(), 1):
                titles[title] = connection.execute(
                    "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
                    " track_number, duration_seconds, metadata) values (%s, %s, %s, %s, %s, 1, %s, 200, '{}'::jsonb)"
                    " returning id", (library_id, albums["cedar"], ids["amber"], f"more-{place}", title,
                                      number)).fetchone()["id"]
                _add_file(connection, root, f"more-{place}", f"/music-root/{EXTRAS}/{title}.flac")
            connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                               " values (%s, 'Amber Cedar', %s)", (GROUP, NOW))
            for number, (mbid, held) in enumerate(joined):
                connection.execute(
                    "insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, media, refreshed_at)"
                    " values (%s, %s, 'Amber Cedar', %s, %s) on conflict (mbid) do nothing",
                    (mbid, GROUP, json.dumps(_release(mbid, [*MAIN, *held])["media"]), NOW))
                connection.execute(
                    "insert into library.album_bonus_joins (library_id, bonus_album_key, state, main_album_key,"
                    " release_mbid, bonus_track_ids, bonus_signature, main_signature)"
                    " values (%s, %s, 'joined', 'rel-cedar', %s, %s, 'b', 'm')",
                    (library_id, f"rel-gone-{number}", mbid, [titles[title] for title in held]))
        repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
        MusicBrainzAlbumReleaseProcessor(repository=repository, client=Client(),
                                         now=lambda: NOW).process_next(worker_id="w")
        named = {track_id: title for title, track_id in titles.items()}
        with isolatedPostgres._connect(setup_url) as connection:
            stored = album_leftovers(connection, library_id, ["rel-cedar"]).get("rel-cedar", [])
            page = {item["path"].rsplit("/", 1)[1].removesuffix(".flac"): item["section"]
                    for item in _album_release_pages(connection, albums["cedar"])[0] if item.get("section")}
            labels = _album_labels(connection, library_id, albums["cedar"])["labels"]
        assert {row["folder"] for row in stored} == {EXTRAS}, "one folder"
        for row in stored:
            assert row["outcome"] != "other_edition" or {
                place["track_id"] for place in row["edition_tracks"]} == set(row["track_ids"])
        return (sorted((row["outcome"], row["release_mbid"], sorted(named[one] for one in row["track_ids"]))
                       for row in stored), page, labels)

    yield run
    isolatedPostgres.reset_application_tables(setup_url)


def test_an_albums_own_extras_and_a_joined_albums_songs_in_one_folder_are_both_stored_and_shown(matched):
    stored, page, labels = matched({"Copper Tide": 3, "Willow Stair": 4, "Night Ferry": 5},
                                   [(ARCADE, ["Copper Tide", "Willow Stair"])])

    assert stored == [("none", None, ["Night Ferry"]), ("other_edition", ARCADE, ["Copper Tide", "Willow Stair"])]
    assert page == {"Copper Tide": BONUS, "Willow Stair": BONUS, "Night Ferry": "LOCAL EXTRAS"}
    assert "MBID: Extra local tracks" in labels


def test_the_songs_of_two_joined_albums_in_one_folder_keep_their_own_editions(matched):
    stored, page, labels = matched({"Copper Tide": 3, "Willow Stair": 4},
                                   [(ARCADE, ["Copper Tide"]), (HARBOUR, ["Willow Stair"])])

    assert stored == [("other_edition", ARCADE, ["Copper Tide"]), ("other_edition", HARBOUR, ["Willow Stair"])]
    assert page == {"Copper Tide": BONUS, "Willow Stair": BONUS}
    assert "MBID: Extra local tracks" not in labels


def test_songs_that_two_joins_name_are_one_set(matched):
    # Joined as a part of the album first, then as an album of their own title: both records name all of them.
    songs = ["Copper Tide", "Willow Stair"]
    stored, page, labels = matched({"Copper Tide": 3, "Willow Stair": 4}, [(ARCADE, songs), (ARCADE, songs)])

    assert stored == [("other_edition", ARCADE, songs)]
    assert page == {"Copper Tide": BONUS, "Willow Stair": BONUS}
    assert "MBID: Extra local tracks" not in labels


def test_a_joined_albums_song_in_a_second_editions_folder_is_not_lost(matched):
    # The folder numbers its files from 1 and repeats an album song: a second edition, with a song of its own.
    stored, page, labels = matched({"Song 1": 1, "Night Ferry": 2, "Copper Tide": 3}, [(ARCADE, ["Copper Tide"])])

    assert stored == [("none", None, ["Night Ferry"]), ("other_edition", ARCADE, ["Copper Tide"])]
    assert page == {"Night Ferry": "LOCAL EXTRAS", "Copper Tide": BONUS}
    assert "MBID: Extra local tracks" in labels
