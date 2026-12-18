"""G-ROW-20: a single tagged with its folder album's title as its artist.

In the flagged folder of "Example Keyboardist - Distant Shore", one file is tagged artist "Distant
Shore", album "Northern Light". The folder's other album names the artist ("folder_artist", read
from the folder projection). When MusicBrainz credits "Northern Light" with that song to Example
Keyboardist, the release is decided even for one song, and the corrections then propose the
credited artist; an artist rename always waits for approval. Hand-built MusicBrainz answers.
"""
from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import pytest

from music_app.services.musicbrainz_client import MusicBrainzClient
from music_app.services.musicbrainz_correction_kinds import AUTO_KINDS, classify
from music_app.services.musicbrainz_release_identity import resolve_album_releases
from tests.py.musicbrainz_test_mirror import OK

RELEASE = "00000000-0000-4000-8000-0000000020e1"
GROUP = "00000000-0000-4000-8000-0000000020e2"
SECOND = "00000000-0000-4000-8000-0000000020f1"
SECOND_GROUP = "00000000-0000-4000-8000-0000000020f2"
SONG = ("Northern Light", 241)


def _client(credited, remote=(SONG,), second_group=False):
    credit = [{"name": credited, "joinphrase": "", "artist": {"id": "00000000-0000-4000-8000-000000002101",
                                                                "name": credited}}]

    def full_release(release_id=RELEASE):
        group = SECOND_GROUP if release_id == SECOND else GROUP
        return {"id": release_id, "title": "Northern Light", "date": "2001", "artist-credit": credit,
                "release-group": {"id": group, "title": "Northern Light", "primary-type": "Single"},
                "media": [{"position": 1, "track-count": len(remote), "tracks": [
                    {"position": number, "number": str(number), "title": title, "length": seconds * 1000,
                     "recording": {"id": f"00000000-0000-4000-8000-0000000022{number:02d}", "title": title,
                                   "length": seconds * 1000}}
                    for number, (title, seconds) in enumerate(remote, start=1)]}]}

    def get_json(url, _agent, **_kwargs):
        parsed = urlparse(url)
        if parsed.path.endswith("/release/"):
            query = parse_qs(parsed.query)["query"][0]
            # MusicBrainz finds the single by its title alone; the local name credits nothing.
            return {"releases": [] if "artist" in query else [{
                "id": release_id, "title": "Northern Light", "date": "2001", "track-count": len(remote),
                "release-group": {"id": group, "title": "Northern Light"}, "artist-credit": credit}
                for release_id, group in ((RELEASE, GROUP), *(((SECOND, SECOND_GROUP),) if second_group else ()))]}, OK
        if parsed.path.endswith("/release") and "release-group=" in parsed.query:
            return {"release-count": 1, "releases": [full_release()]}, OK
        if parsed.path.endswith(f"/release/{RELEASE}") or parsed.path.endswith(f"/release/{SECOND}"):
            return full_release(parsed.path.rsplit("/", 1)[-1]), OK
        if "/artist/" in parsed.path:
            return {"id": parsed.path.rsplit("/", 1)[-1], "name": credited, "aliases": []}, OK
        if "/release-group/" in parsed.path:
            return {"id": parsed.path.rsplit("/", 1)[-1], "title": "Northern Light", "primary-type": "Single", "first-release-date": "2001"}, OK
        raise AssertionError(f"unexpected request {url}")
    return MusicBrainzClient(base_url="http://127.0.0.1:5050/ws/2", user_agent="Test", get_json=get_json)


def _resolve(credited, *, folder_artist, remote=(SONG,), second_group=False):
    album = {"id": 1, "title": "Northern Light", "year": 2001, "tracks": [
        {"title": SONG[0], "duration_seconds": SONG[1], "disc_number": 1, "track_number": 1}]}
    if folder_artist:
        album["folder_artist"] = folder_artist
    context = {"local_name": "Distant Shore", "artist_mbid": None, "albums": [album]}
    [result] = resolve_album_releases(context, client=_client(credited, remote, second_group))["albums"]
    return result


def test_the_folder_albums_artist_credited_with_the_song_decides_the_single():
    result = _resolve("Example Keyboardist", folder_artist="Example Keyboardist")
    assert (result["state"], result["release_mbid"]) == ("release", RELEASE)
    assert "folder_artist" in result["signals"]
    # The artist rename it leads to is a big change: it always waits for approval.
    kind = classify("album_artist", "Distant Shore", "Example Keyboardist")
    assert kind not in AUTO_KINDS


@pytest.mark.parametrize("credited,folder_artist,remote", [
    ("Example Keyboardist", None, (SONG,)),  # no flagged folder album names the artist
    ("Other Singer", "Example Keyboardist", (SONG,)),  # MusicBrainz credits someone else
    ("Example Keyboardist", "Example Keyboardist", (("Northern Light", 262),)),  # another recording
    ("Example Keyboardist", "Example Keyboardist", (SONG, ("Evening Tide", 200))),  # not this single
], ids=["no folder album", "another credit", "another length", "another tracklist"])
def test_without_the_folder_album_credit_and_the_same_song_nothing_is_decided(credited, folder_artist, remote):
    result = _resolve(credited, folder_artist=folder_artist, remote=remote)
    assert result["state"] != "release"


def test_two_singles_of_the_folder_artist_with_the_song_decide_nothing():
    result = _resolve("Example Keyboardist", folder_artist="Example Keyboardist", second_group=True)
    assert result["state"] != "release"
