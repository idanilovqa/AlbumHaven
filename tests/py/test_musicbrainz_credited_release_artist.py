"""Delivery 2: a release is accepted for a local album only when its credit names the local artist.

An artist with no MusicBrainz identity has its albums searched by title, with its name and
then without; the title-alone search also finds other artists' releases with the same songs
(a cover, a single by the original singer). Such a release is this album's only when every song
and every length is the same: the local artist tag is then wrong for this album.
"""
from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import pytest

from music_app.services.musicbrainz_album_credit_match import credit_names_artist
from music_app.services.musicbrainz_client import MusicBrainzClient
from music_app.services.musicbrainz_release_identity import resolve_album_releases
from tests.py.musicbrainz_test_mirror import OK

RELEASE = "00000000-0000-4000-8000-0000000000e1"
GROUP = "00000000-0000-4000-8000-0000000000e2"
TRACKS = [("Won't Say Why", 186), ("Turn It Up", 154)]


def _credit(*names):
    return [{"name": name, "joinphrase": " & " if index < len(names) - 1 else "",
             "artist": {"id": f"00000000-0000-4000-8000-0000000001{index:02d}", "name": name}}
            for index, name in enumerate(names)]


def _client(credited, *, by_name=False, remote=TRACKS, aliases=()):
    """MusicBrainz with one release credited to ``credited``, found by the title-alone search,
    or ``by_name`` by the search with the local name, which MusicBrainz matched on that name."""
    def get_json(url, _agent, **_kwargs):
        parsed = urlparse(url)
        if parsed.path.endswith("/release/"):
            query = parse_qs(parsed.query)["query"][0]
            releases = [] if ("artist" in query) != by_name else [{
                "id": RELEASE, "title": "Won't Say Why", "date": "2002", "track-count": len(remote),
                "release-group": {"id": GROUP, "title": "Won't Say Why"}, "artist-credit": _credit(*credited)}]
            return {"releases": releases}, OK
        if parsed.path.endswith("/release") and "release-group=" in parsed.query:
            # The group's browse lists the one release.
            return {"release-count": 1, "releases": [get_json(url.replace("/release?", f"/release/{RELEASE}?"),
                                                              _agent)[0]]}, OK
        if parsed.path.endswith(f"/release/{RELEASE}"):
            return {"id": RELEASE, "title": "Won't Say Why", "date": "2002", "artist-credit": _credit(*credited),
                    "release-group": {"id": GROUP, "title": "Won't Say Why", "primary-type": "Single"},
                    "media": [{"position": 1, "track-count": len(remote), "tracks": [
                        {"position": number, "number": str(number), "title": title, "length": seconds * 1000,
                         "recording": {"id": f"00000000-0000-4000-8000-0000000002{number:02d}", "title": title,
                                       "length": seconds * 1000}}
                        for number, (title, seconds) in enumerate(remote, start=1)]}]}, OK
        if "/artist/" in parsed.path:
            return {"id": parsed.path.rsplit("/", 1)[-1], "name": credited[0],
                    "aliases": [{"name": alias, "primary": False} for alias in aliases]}, OK
        if parsed.path.endswith(f"/release-group/{GROUP}"):
            return {"id": GROUP, "title": "Won't Say Why", "primary-type": "Single", "first-release-date": "2002"}, OK
        if parsed.path.endswith("/release-group/"):
            return {"release-groups": []}, OK
        if parsed.path.endswith("/recording/"):
            # The songs of an album left unresolved, searched as recordings: on no other release.
            return {"recordings": []}, OK
        raise AssertionError(f"unexpected request {url}")
    return MusicBrainzClient(base_url="http://127.0.0.1:5050/ws/2", user_agent="Test", get_json=get_json)


def _resolve(local_name, credited, *, by_name=False, remote=TRACKS, aliases=()):
    context = {"local_name": local_name, "artist_mbid": None, "albums": [{
        "id": 1, "title": "Won't Say Why", "year": 2002, "tracks": [
            {"title": title, "duration_seconds": seconds, "disc_number": 1, "track_number": number}
            for number, (title, seconds) in enumerate(TRACKS, start=1)]}]}
    [album] = resolve_album_releases(context, client=_client(credited, by_name=by_name, remote=remote, aliases=aliases))["albums"]
    return album


def test_another_artists_release_with_every_song_and_length_is_accepted_and_flagged():
    # The local artist tag is wrong for this album: Edits Queue proposes the credited artist.
    album = _resolve("Ada North", ["Ben South"])

    assert (album["state"], album["release_mbid"]) == ("release", RELEASE)
    assert "artist_differs" in album["signals"]


@pytest.mark.parametrize("remote", [
    [("Won't Say Why", 186), ("Turn It Up", 174)],  # a length differs: another recording
    [("Won't Say Why", 186)],  # a song is missing
    [("Won't Say Why", 186), ("Come Along With Us", 154)],  # a song differs
    [("Won't Say Why", 186), ("Turn It Up", 154), ("Driftwood", 186)],  # a song is added
], ids=["a length", "a missing song", "another song", "an added song"])
def test_another_artists_release_that_differs_in_any_song_or_length_is_never_accepted(remote):
    album = _resolve("Ada North", ["Ben South"], remote=remote)

    assert (album["state"], album["diagnostic"], album["release_mbid"]) == ("unresolved", "artist_differs", None)


def test_a_release_the_name_search_found_is_accepted_under_another_credited_name():
    # The search with the name "Sorano" found the release; its credit reads 空野, an artist
    # MusicBrainz also knows as Sorano.
    assert _resolve("Sorano", ["空野"], by_name=True, aliases=["Sorano"])["state"] == "release"


def test_a_release_the_name_search_found_under_an_unrelated_credit_needs_every_song_and_length():
    other = _resolve("Sorano", ["Nora Vance"], by_name=True, remote=[TRACKS[0], ("Shoulder Star", 199)])
    assert (other["state"], other["diagnostic"]) == ("unresolved", "artist_differs")


def test_a_release_credited_to_the_local_artist_is_accepted():
    assert _resolve("Dunmore", ["Dunmore"])["state"] == "release"


def test_a_collaboration_is_accepted_when_its_credit_names_one_of_its_participants():
    assert _resolve("Dunmore & Friend", ["Dunmore", "Somebody Else"])["state"] == "release"


def test_a_various_artists_album_takes_the_release_musicbrainz_credits_to_a_band():
    assert _resolve("Various Artists", ["The Band"])["state"] == "release"


@pytest.mark.parametrize("local_name, credits, names", [
    ("Dunmore", [{"name": "Dunmore", "artist_name": "Aimee Dunmore"}], True),
    ("The Dunmore", [{"name": "dunmore", "artist_name": "Dunmore"}], True),
    ("Dunmore", [{"name": "Nora Vance", "artist_name": "Nora Vance"}], False),
    ("North/South", [{"name": "North", "artist_name": "North", "join_phrase": "/"},
                     {"name": "South", "artist_name": "South"}], True),
    ("Ellis Brandt & Ray Calloway", [{"name": "Ellis Brandt", "artist_name": "Ellis Brandt"}], True),
    # MusicBrainz's own duo artist, named by its members' surnames.
    ("Tam Hollis & Corin Varga", [{"name": "Varga & Hollis", "artist_name": "Varga & Hollis"}], True),
    ("Peter Andrel & Lena Morrow", [{"name": "Andrel/Morrow", "artist_name": "Andrel/Morrow"}], True),
    ("Tam Hollis & Corin Varga", [{"name": "Varga & Smith", "artist_name": "Varga & Smith"}], False),
    ("Various Artists", [{"name": "The Band", "artist_name": "The Band"}], True),
    ("", [{"name": "Dunmore", "artist_name": "Dunmore"}], False),
])
def test_a_credit_names_the_local_artist_by_any_participant(local_name, credits, names):
    assert credit_names_artist(local_name, credits) is names


def _resolve_matched(credited, monkeypatch, *, albums=1):
    """A local artist with its own MusicBrainz identity whose album no release of its own has."""
    from music_app.services import musicbrainz_release_identity as module

    def unresolved(candidate, albums_, *_args, **_kwargs):
        candidate["albums"] = [{"title": None, "group": None, "remote": {}, "signals": set(), "level": None,
                                "release_id": None, "disc": None, "alternatives": []} for _ in albums_]
        candidate["titled"] = [[] for _ in albums_]

    monkeypatch.setattr(module, "_gather_album_evidence", unresolved)
    for step in ("_match_release_titles", "_compare_tracks", "_match_tracks_alone", "_match_by_track_titles",
                 "_match_box_set_discs"):
        monkeypatch.setattr(module, step, lambda *_args, **_kwargs: None)
    context = {"local_name": "Ada North", "artist_mbid": "00000000-0000-4000-8000-0000000003a1", "albums": [{
        "id": index, "title": "Won't Say Why", "year": 2002, "tracks": [
            {"title": title, "duration_seconds": seconds, "disc_number": 1, "track_number": number}
            for number, (title, seconds) in enumerate(TRACKS, start=1)]} for index in range(1, albums + 1)]}
    return resolve_album_releases(context, client=_client(credited, by_name=True))["albums"]


def test_an_album_of_a_matched_artist_is_found_under_its_ensembles_credit(monkeypatch):
    [album] = _resolve_matched(["Ada North Quartet"], monkeypatch)

    assert (album["state"], album["release_mbid"]) == ("release", RELEASE)
    assert "artist_differs" not in album["signals"]


def test_the_credit_search_runs_for_six_unresolved_albums_of_an_artist_at_most(monkeypatch):
    albums = _resolve_matched(["Ada North Quartet"], monkeypatch, albums=8)

    assert [album["state"] for album in albums] == ["release"] * 6 + ["unresolved"] * 2


def test_another_artists_release_never_decides_an_album_of_a_matched_artist(monkeypatch):
    [album] = _resolve_matched(["Ben South"], monkeypatch)

    assert (album["state"], album["release_mbid"]) == ("unresolved", None)
