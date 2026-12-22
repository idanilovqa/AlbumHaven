"""An album whose artist has no MusicBrainz identity is searched by the name its release credits.

MusicBrainz's ``artistname`` field holds the credited artist's own name; a release credited
"Kestova" to an artist whose own name is written in another script ("ケストヴァ") is found only by
``artist`` (the credit as printed). A misspelt local name ("Kestovva") is reached by fuzzy words.
"""
from __future__ import annotations

from urllib.parse import parse_qs, urlparse

from music_app.services.musicbrainz_client import MusicBrainzClient
from music_app.services.musicbrainz_release_identity import resolve_album_releases

RELEASE = "00000000-0000-4000-8000-0000000000c1"
GROUP = "00000000-0000-4000-8000-0000000000c2"
ARTIST = "00000000-0000-4000-8000-0000000000c3"
TITLES = ["Opening", "Second Light", "Harbor", "Long Walk"]


def _album(title="Northern Glass"):
    return {"id": 7, "title": title, "year": 2004,
            "tracks": [{"id": n, "title": name, "duration_seconds": 200 + n, "disc_number": None, "track_number": n}
                       for n, name in enumerate(TITLES, start=1)]}


def _payloads(credited="Kestova"):
    release = {"id": RELEASE, "title": "Northern Glass", "date": "2004-05-25", "track-count": 4,
               "release-group": {"id": GROUP, "title": "Northern Glass", "primary-type": "Album"},
               "artist-credit": [{"name": credited, "joinphrase": "", "artist": {"id": ARTIST, "name": "ケストヴァ"}}]}
    full = {**release, "status": "Official", "media": [{"position": 1, "format": "CD", "track-count": 4, "tracks": [
        {"position": n, "title": name, "length": (200 + n) * 1000, "recording": {"id": f"rec-{n}", "title": name}}
        for n, name in enumerate(TITLES, start=1)]}]}
    return release, full


def _client(asked, matches):
    """Answers a release search only when ``matches(query)``; the release lookup always."""
    release, full = _payloads()

    def get_json(url, _agent, **_kwargs):
        parsed = urlparse(url)
        asked.append(parsed.path + "?" + parsed.query)
        if parsed.path.endswith("/release/") and "query" in parse_qs(parsed.query):
            query = parse_qs(parsed.query)["query"][0]
            return ({"count": 1, "releases": [release]} if matches(query) else {"count": 0, "releases": []}), {}
        if parsed.path.endswith(f"/release/{RELEASE}"):
            return full, {}
        if parsed.path.endswith(f"/release-group/{GROUP}"):
            return {"id": GROUP, "title": "Northern Glass", "primary-type": "Album",
                    "first-release-date": "2004-05-25"}, {}
        return None, {"status": "network", "http_status": 404}
    return MusicBrainzClient(base_url="http://127.0.0.1:5050/ws/2", user_agent="Test", get_json=get_json)


def _resolve(local_name, client):
    context = {"local_artist_id": 3, "local_name": local_name, "artist_mbid": None, "canonical_name": None,
               "albums": [_album()]}
    return resolve_album_releases(context, client=client)


def test_a_release_credited_by_the_local_name_is_found_when_the_artists_own_name_differs():
    asked = []
    outcome = _resolve("Kestova", _client(asked, lambda query: 'artist:"Kestova"' in query))

    [album] = outcome["albums"]
    assert (album["state"], album["release_mbid"]) == ("release", RELEASE)
    searches = [url for url in asked if "query=" in url]
    assert "artistname" in searches[0], "the credited artist's own name is still asked first"


def test_a_misspelt_local_name_reaches_the_credit_by_fuzzy_words():
    asked = []
    outcome = _resolve("Kestovva", _client(asked, lambda query: "artist:(Kestovva~)" in query))

    [album] = outcome["albums"]
    assert album["release_mbid"] == RELEASE
    assert album["state"] in {"release", "release_group"}


def test_a_name_no_credit_carries_finds_nothing_by_the_credited_name_steps():
    asked = []
    outcome = _resolve("Kestova", _client(asked, lambda query: False))

    [album] = outcome["albums"]
    assert album["state"] == "unresolved"


def test_a_display_name_is_never_searched_as_a_printed_credit():
    asked = []
    _resolve("Various Artists", _client(asked, lambda query: False))

    assert not [url for url in asked if "artist%3A" in url or "artist:" in url], "every compilation prints it"
