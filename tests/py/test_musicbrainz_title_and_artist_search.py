"""An album searched by its title and artist name in MusicBrainz's release-group index, and another credit
that is the same act (matcher 11).

When the release searches find none of the artist's releases, the release-group index is searched by the
album's title and the artist's name; a group found there decides only through the usual track checks.
Another credit counts only when it is the same act: a name holding the local one or held in it ("Lantern
Collective" and "Lantern Collective II"), or an alias MusicBrainz records; never Various Artists or an
unrelated artist. Such a release is flagged as credited elsewhere ("artist_differs").
Hand-built mirror; nothing calls MusicBrainz.
"""
from __future__ import annotations

from urllib.parse import parse_qs, urlparse

from music_app.services.musicbrainz_client import MusicBrainzClient
from music_app.services.musicbrainz_release_identity import _credited_release
from tests.py.test_musicbrainz_unsure_artist_releases import CREDITED, GROUP, RELEASE, TRACKS, _album, _Mirror


class _GroupMirror(_Mirror):
    """Release searches find nothing; the release-group search finds the one group."""

    remaining = 100

    def __init__(self, *, group_credit="Lantern Collective", **options):
        super().__init__(credit=group_credit, **options)
        self.group_credit = group_credit
        self.group_queries = []

    def call(self, method, *args, **kwargs):
        if method == "search_releases":
            self.calls.append(method)
            return {"classification": "not_found", "releases": []}
        if method == "search_release_groups":
            self.calls.append(method)
            self.group_queries.append((args, kwargs))
            return {"classification": "complete", "release_groups": [{
                "id": GROUP, "title": self.title, "first_release_date": self.date,
                "credits": [{"name": self.group_credit, "artist_mbid": CREDITED, "artist_name": self.group_credit}]}]}
        if method == "release_group_tracks":
            self.calls.append(method)
            return {"classification": "complete", "release_id": RELEASE, "other_releases": False,
                    "tracks": [{"position": index + 1, "title": name, "length": (200 + index) * 1000}
                               for index, name in enumerate(self.tracks)]}
        return super().call(method, *args, **kwargs)


def _decided(album, local_name, mirror):
    result, release = _credited_release(album, local_name, mirror)
    return result["state"], sorted(result["signals"]), (release or {}).get("id")


# Rule 6: title and artist name in the release-group index --------------------------------------------

def test_the_client_searches_release_groups_by_title_and_artist_words():
    urls = []

    def get_json(url, _user_agent, **_kwargs):
        urls.append(url)
        return {"release-groups": [{
            "id": GROUP, "title": "Lantern Gate", "first-release-date": "2016-03-01", "primary-type": "Album",
            "artist-credit": [{"name": "Lantern Collective", "joinphrase": "",
                               "artist": {"id": CREDITED, "name": "Lantern Collective"}}]}]}, {"status": "network"}

    client = MusicBrainzClient(base_url="https://mirror.test/ws/2", user_agent="AlbumHaven/Test", get_json=get_json)
    found = client.search_release_groups("It's Lantern Gate", "Lantern Collective")

    query = parse_qs(urlparse(urls[0]).query)["query"][0]
    assert urlparse(urls[0]).path == "/ws/2/release-group/"
    assert query == "releasegroup:(It's Lantern Gate) AND artist:(Lantern Collective)"
    assert found == {"classification": "complete", "release_groups": [{
        "id": GROUP, "title": "Lantern Gate", "first_release_date": "2016-03-01",
        "credits": [{"name": "Lantern Collective", "artist_mbid": CREDITED, "artist_name": "Lantern Collective",
                     "join_phrase": ""}]}]}


def test_a_group_found_by_title_and_artist_decides_through_its_tracks():
    mirror = _GroupMirror()
    state, signals, release = _decided(_album(), "Lantern Collective", mirror)
    assert (state, release) == ("release", RELEASE)
    assert {"track_list", "track_count"} <= set(signals) and "artist_differs" not in signals
    assert mirror.group_queries == [(("Lantern Gate", "Lantern Collective"), {})]


def test_a_group_found_by_title_and_artist_with_other_tracks_decides_nothing():
    mirror = _GroupMirror(tracks=["Ember Road", "Salt Meadow", "Far Signal", "Grey Pier", "Low Tide"])
    assert _decided(_album(), "Lantern Collective", mirror)[0] == "unresolved"


# Rule 7: another credit only when it is the same act ----------------------------------------------------

def test_a_group_credited_to_a_name_holding_the_artists_or_held_in_it_decides_flagged():
    for local_name, credit in (("Lantern Collective", "Lantern Collective II"), ("Lantern Collective II", "Lantern Collective")):
        state, signals, _release = _decided(_album(), local_name, _GroupMirror(group_credit=credit))
        assert state == "release" and "artist_differs" in signals, (local_name, credit)


def test_a_group_credited_to_an_unrelated_artist_or_various_artists_never_decides():
    for local_name, credit in (("Lantern Collective", "Orin Vale"), ("Lantern Collective", "Various Artists"),
                               ("Various Artists", "Lantern Collective")):
        mirror = _GroupMirror(group_credit=credit)
        assert _decided(_album(), local_name, mirror)[0] == "unresolved", (local_name, credit)
        assert "release_group_tracks" not in mirror.calls


def test_a_release_credited_to_a_contained_name_needs_only_the_artists_own_evidence():
    # Two of three songs: enough for the artist's own release, and for the same act's.
    partly = _Mirror(credit="Lantern Collective II", tracks=[*TRACKS[:2], "Ember Road"])
    state, signals, _release = _decided(_album(), "Lantern Collective", partly)
    assert state == "release" and "artist_differs" in signals


def test_the_artists_own_release_found_by_an_alias_is_never_flagged_as_credited_elsewhere():
    state, signals, _release = _decided(_album(), "Laterna Kollektiv", _Mirror(aliases=["Laterna Kollektiv"]))
    assert state == "release" and "artist_differs" not in signals


# Numbered titles, and folder names when the tags name no artist ----------------------------------------

NAMES = ["Lantern Gate", "Copper Tide", "Northbound", "Salt Meadow", "Far Signal"]


def test_numbered_titles_found_by_title_and_artist_decide_on_their_lengths():
    album = _album(tracks=[f"Track {number:02d}" for number in range(1, 6)])
    state, signals, release = _decided(album, "Lantern Collective", _GroupMirror(tracks=NAMES))
    assert (state, release) == ("release", RELEASE) and "lengths_only" in signals


def _in_folder(album, folder):
    for track in album["tracks"]:
        track["folder"] = folder
    return album


def test_an_album_whose_tags_name_no_artist_is_searched_by_its_folder_names():
    for local_name in ("", "Various Artists", "Unknown Artist"):
        mirror = _GroupMirror()
        album = _in_folder(_album(), "Collected/Lantern Collective - 2016 - Lantern Gate")
        state, _signals, release = _decided(album, local_name, mirror)
        assert (state, release) == ("release", RELEASE), local_name
        assert mirror.group_queries == [(("Lantern Gate", "Lantern Collective"), {})]
    # "Year - Album" under the artist's own folder.
    mirror = _GroupMirror()
    album = _in_folder(_album(), "Lantern Collective/2016 - Lantern Gate")
    assert _decided(album, "", mirror)[0] == "release"


def test_a_folder_name_is_only_a_hint_the_credit_must_agree_with():
    mirror = _GroupMirror()
    album = _in_folder(_album(), "Various Artists - 2016 - Lantern Gate")
    assert _decided(album, "", mirror)[0] == "unresolved" and mirror.group_queries == []
    mirror = _GroupMirror(group_credit="Orin Vale")
    album = _in_folder(_album(), "Lantern Collective - 2016 - Lantern Gate")
    assert _decided(album, "", mirror)[0] == "unresolved"
    # A named artist is searched by its own name, never by a folder's.
    mirror = _GroupMirror()
    _decided(_in_folder(_album(), "Orin Vale - 2016 - Lantern Gate"), "Lantern Collective", mirror)
    assert mirror.group_queries == [(("Lantern Gate", "Lantern Collective"), {})]


def test_an_album_its_artists_groups_leave_undecided_is_searched_by_title_and_artist_too():
    from music_app.services.musicbrainz_release_identity import _search_unmatched_titles
    album = _album()
    for state, diagnostic in (("release_group", None), ("unresolved", "title_only"), ("unresolved", "tracks_differ")):
        results = [{"local_album_id": album["id"], "state": state, "diagnostic": diagnostic, "signals": ["track_list"],
                    "release_group_mbid": "00000000-0000-4000-8000-00000000ffff" if state != "unresolved" else None}]
        releases = _search_unmatched_titles([album], results, "Lantern Collective", _GroupMirror())
        assert (results[0]["state"], results[0]["release_mbid"]) == ("release", RELEASE)
        assert RELEASE in releases
    # A release already decided is never searched again.
    mirror = _GroupMirror()
    decided = [{"local_album_id": album["id"], "state": "release", "diagnostic": None, "signals": []}]
    _search_unmatched_titles([album], decided, "Lantern Collective", mirror)
    assert "search_release_groups" not in mirror.calls
