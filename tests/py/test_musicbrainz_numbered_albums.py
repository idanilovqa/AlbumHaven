"""A whole lookup of albums titled as numbered parts whose releases name no part: each is decided to the release its
songs and lengths are those of, never to another of the same name. Hand-built groups; nothing calls MusicBrainz."""
from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import pytest

from music_app.services.musicbrainz_client import MusicBrainzClient
from music_app.services.musicbrainz_release_identity import resolve_album_releases
from tests.py.musicbrainz_test_mirror import OK

ARTIST = "5d1f0c3a-7b2e-4c11-9a40-00000000a0f1"
SONGS = {1: ["North Gate", "Ash Field", "Copper Hill", "Dune Light", "Glass Bay"],
         2: ["Ivy Court", "Moss Bank", "Salt Pier", "Fern Mile", "Low Lamp"],
         3: ["Quarry Bell", "Tin Orchard", "Wet Slate", "Last Ferry", "Kiln Road"]}
SECONDS = {1: [301, 254, 412, 198, 367], 2: [280, 333, 449, 205, 262], 3: [244, 391, 187, 310, 275]}


def _id(kind: str, number: int) -> str:
    """Of a group ("b"), its first release ("c") or its later edition ("d")."""
    return f"5d1f0c3a-7b2e-4c11-9a40-0000000{kind}{number:04d}"


def _client(listed):
    """An artist's groups: number -> (title, year, songs, seconds, the title of a later edition or None)."""
    credit = [{"name": "Varrow", "joinphrase": "", "artist": {"id": ARTIST, "name": "Varrow"}}]

    def group(number):
        title, year, *_ = listed[number]
        return {"id": _id("b", number), "title": title, "first-release-date": year, "primary-type": "Album",
                "secondary-types": []}

    def release(number, kind="c"):
        title, year, songs, seconds, edition = listed[number]
        return {"id": _id(kind, number), "title": edition if kind == "d" else title, "date": year if kind == "c" else "2010", "status": "Official", "artist-credit": credit,
                "release-group": group(number), "media": [{"position": 1, "format": "CD",
                    "track-count": len(songs), "tracks": [{"position": place, "title": song, "length": length and length * 1000}
                        for place, (song, length) in enumerate(zip(songs, seconds), start=1)]}]}

    def releases(numbers):
        return [release(number, kind) for number in numbers for kind in "cd" if kind == "c" or listed[number][4]]

    def get_json(url, _agent, **_kwargs):
        parsed, query = urlparse(url), parse_qs(urlparse(url).query)
        path, last = parsed.path, parsed.path.rsplit("/", 1)[-1]
        if path.endswith("/release-group") and "artist" in query:
            return {"release-group-count": len(listed), "release-groups": [group(number) for number in listed]}, OK
        if path.endswith("/release") and "artist" in query:
            return {"release-count": len(releases(listed)), "releases": releases(listed)}, OK
        if path.endswith("/release") and "release-group" in query:
            found = releases([int(query["release-group"][0][-4:])])
            return {"release-count": len(found), "releases": found}, OK
        if path.endswith(("/release/", "/recording/")):
            return {"count": 0, "releases": [], "recordings": []}, OK
        if path.endswith("/release-group/"):
            return {"release-groups": []}, OK
        if "/release-group/" in path:
            return group(int(last[-4:])), OK
        if "/release/" in path:
            return release(int(last[-4:]), last[-5]), OK
        raise AssertionError(f"unexpected request {url}")

    return MusicBrainzClient(base_url="http://127.0.0.1:5050/ws/2", user_agent="Test", get_json=get_json)


def _decided(listed, *albums):
    outcome = resolve_album_releases({"artist_mbid": ARTIST, "canonical_name": "Varrow", "local_name": "Varrow", "albums": [
        {"id": number, "title": title, "year": year, "tracks": [
            {"title": song, "duration_seconds": length, "disc_number": 1, "track_number": place}
            for place, (song, length) in enumerate(zip(SONGS[number], SECONDS[number]), start=1)]}
        for number, title, year in albums]}, client=_client(listed))
    return {album["local_album_id"]: album["release_mbid"] and album["release_group_mbid"] for album in outcome["albums"]}


ALBUMS = [(1, "Varrow 1 (Kiln)", 1977), (2, "Varrow 2 (Slate)", 1978), (3, "Varrow 3 (Fern)", 1980)]


def _named_alike(*numbers):
    """Groups named after the artist alone, each found by the later edition that has its byname."""
    return {number: ("Varrow", str(year), SONGS[number], SECONDS[number], title.split("(")[1].rstrip(")"))
            for number, title, year in ALBUMS if number in numbers}


def test_albums_told_apart_by_their_number_alone_each_find_their_own_release():
    assert _decided(_named_alike(1, 2, 3), *ALBUMS) == {number: _id("b", number) for number in (1, 2, 3)}


@pytest.mark.parametrize("missing", [1, 2, 3])
def test_a_numbered_album_never_takes_the_release_of_another(missing):
    listed = _named_alike(*{1, 2, 3} - {missing})
    assert _decided(listed, *ALBUMS) == {number: _id("b", number) if number in listed else None for number in (1, 2, 3)}


@pytest.mark.parametrize(("title", "other_seconds", "found"), [
    ("Far Shore", 0, True), ("Far Shore", 25, False),  # The volume's own release; an older album of its songs.
    ("Tide Chest, Volume 6", 0, False)])
def test_a_volume_is_never_an_unrelated_album_of_its_name(title, other_seconds, found):
    seconds = [length + other_seconds * (-1) ** place for place, length in enumerate(SECONDS[1])]
    listed = {7: (title, "2002", SONGS[1], seconds, None)}
    assert _decided(listed, (1, "Tide Chest Volume 7: Far Shore", 2002)) == {1: _id("b", 7) if found else None}


def test_a_numbered_album_found_by_a_byname_alone_still_needs_its_own_songs():
    # The group of the first album has an edition under the second one's byname.
    listed = {1: ("Varrow", "1977", SONGS[1], SECONDS[1], "Slate")}
    assert _decided(listed, ALBUMS[1]) == {2: None}


NO_LENGTHS = [None] * 5


@pytest.mark.parametrize(("others", "found"), [
    ({}, True),
    # The next volume, with songs of its own; then one listing the same songs, and an album of the same name that does.
    ({8: ("Tide Chest 8", "2003", SONGS[2], NO_LENGTHS, None)}, True),
    ({8: ("Tide Chest 8", "2003", SONGS[1], NO_LENGTHS, None)}, False),
    ({8: ("Slow Tide II", "2003", SONGS[1], NO_LENGTHS, None)}, False),
    ({8: ("Far Shore", "1990", SONGS[1], [length + 40 for length in SECONDS[1]], None)}, False)])
def test_a_release_without_any_length_is_the_numbered_album_whose_songs_no_other_release_lists(others, found):
    listed = {7: ("Far Shore", "2002", SONGS[1], NO_LENGTHS, None), **others}
    assert _decided(listed, (1, "Tide Chest 7: Far Shore", 2002)) == {1: _id("b", 7) if found else None}


@pytest.mark.parametrize(("songs", "seconds"), [
    (SONGS[1][:4] + ["Other Song"], NO_LENGTHS), (SONGS[1][1:] + SONGS[1][:1], NO_LENGTHS),
    (SONGS[1] + ["Extra Song"], [*NO_LENGTHS, None]), (SONGS[1], [None] * 4 + [30])])
def test_without_lengths_every_song_pairs_in_order_or_the_release_is_refused(songs, seconds):
    listed = {7: ("Far Shore", "2002", songs, seconds, None)}
    assert _decided(listed, (1, "Tide Chest 7: Far Shore", 2002)) == {1: None}
