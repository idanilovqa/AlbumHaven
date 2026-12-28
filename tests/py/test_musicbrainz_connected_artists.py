"""A release credited to another artist: when MusicBrainz connects the two, when the songs alone prove it, and that a
word the titles share never matches anything, on any search path. Every name is invented; nothing calls MusicBrainz."""
from __future__ import annotations

import urllib.parse

import pytest

from music_app.services.musicbrainz_client import MusicBrainzClient
from music_app.services.musicbrainz_release_identity import (
    _connection,
    _other_artists_release,
    certainty_marker,
    resolve_album_releases,
)
from music_app.services.musicbrainz_untagged_folders import match_folder
from tests.py.musicbrainz_test_mirror import OK
from tests.py.test_musicbrainz_untagged_folders import HARBOUR, MusicBrainz, _folder, _mbid, _songs

SHORT = HARBOUR[:3]
IN_DOUBT = ("owner_check", ["artist_differs"])


class _Linked(MusicBrainz):
    """MusicBrainz with the credited artist's aliases and relationships, and who made a release's songs."""

    def __init__(self, *, aliases=(), links=(), makers=()):
        super().__init__()
        self.aliases, self.links, self.makers = aliases, links, makers

    def _answer(self, url, agent, **options):
        answer, outcome = super()._answer(url, agent, **options)
        inc = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("inc", [""])[0].split()
        if "/artist/" in url and "artist-rels" in inc:
            answer = {**answer, "aliases": [{"name": name} for name in self.aliases], "relations": _relations(self.links)}
        elif "work-level-rels" in inc:
            answer = {"id": answer["id"], "media": [{"tracks": [{"recording": {"relations": [
                {"type": "performance", "work": {"relations": _relations(self.makers)}}]}}]}]}
        return answer, outcome


def _relations(links):
    return [{"type": kind, "artist": {"id": _mbid(700 + place), "name": name}}
            for place, (kind, name) in enumerate(links)]


def _resolved(musicbrainz, titles=SHORT, *, artist="Orin Vale", album="Harbour", seconds=200):
    tracks = [{"id": place, "title": title, "duration_seconds": length, "disc_number": 1, "track_number": place}
              for place, (title, length) in enumerate(_songs(titles, seconds), start=1)]
    outcome = resolve_album_releases({"local_name": artist, "artist_mbid": None, "albums": [
        {"id": 1, "title": album, "year": 2026, "tracks": tracks}]}, client=musicbrainz.client())
    [result] = outcome["albums"]
    return result


def _marker(result):
    return certainty_marker(result["state"], result["signals"])


def _harbour(titles=SHORT, artist="Amberline", **linked):
    musicbrainz = _Linked(**linked)
    musicbrainz.add("Harbour", artist, _songs(titles))
    return musicbrainz


# An unconnected artist ------------------------------------------------------------------------------------

def test_three_songs_do_not_prove_an_unconnected_artists_release_and_four_do():
    three = _resolved(_harbour())
    assert three["state"] == "release" and "credit_unproven" in three["signals"] and _marker(three) == IN_DOUBT
    four = _harbour(HARBOUR[:4])
    result = _resolved(four, HARBOUR[:4])
    assert "artist_differs" in result["signals"] and _marker(result) == (None, None)
    assert not [url for url in four.asked if "artist-rels" in url], "the songs prove it: nothing more is asked"


def test_a_folder_naming_the_credited_artist_proves_even_one_song():
    from music_app.services.musicbrainz_release_identity import _settle_credits

    signals = ["artist_differs", "durations", "folder_artist", "track_count", "track_list"]
    result = {"local_album_id": 1, "state": "release", "release_mbid": "release", "signals": signals}
    _settle_credits({"local_name": "Harbour"}, [{"id": 1, "tracks": [{"title": "Copper Tide"}]}],
                    {"albums": [result], "releases": {}}, _Links())
    assert result["signals"] == signals and _marker(result) == (None, None)


def _others(*credits, dates=("2026", "2026")):
    """Releases of several artists with the same songs, as a title search lists them."""
    tracks = [{"title": title, "length": seconds * 1000} for title, seconds in _songs(HARBOUR)]
    listed = [({"id": f"r-{place}", "release_group_id": f"g-{place}", "title": "Harbour", "date": date,
                "track_count": len(tracks)}, "exact") for place, date in enumerate(dates[:len(credits)])]

    class Mirror:
        def call(self, method, release_id):
            place = int(release_id.removeprefix("r-"))
            return {"release": {"id": release_id, "media": [{"position": 1, "tracks": tracks}],
                                "artist_credit": [{"name": credits[place], "artist_mbid": credits[place]}]}}

    album = {"id": 1, "title": "Harbour", "year": 2026, "tracks": [
        {"title": title, "duration_seconds": seconds, "disc_number": 1, "track_number": place}
        for place, (title, seconds) in enumerate(_songs(HARBOUR), start=1)]}
    return _other_artists_release(album, listed, Mirror())


def test_two_artists_releases_that_fit_equally_well_prove_neither():
    result, release = _others("amberline", "vela-coast")
    assert release["id"] == "r-0" and "credit_rival" in result["signals"]
    # The same artist's other release changes nothing of whose album it is, and the tag's year tells two apart.
    assert "credit_rival" not in _others("amberline", "amberline")[0]["signals"]
    result, release = _others("amberline", "vela-coast", dates=("1999", "2026"))
    assert release["id"] == "r-1" and "credit_rival" not in result["signals"]


# A connected artist ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("kind, signal", [
    ("member of band", "related_artist"), ("is person", "related_artist"), ("artist rename", "related_artist"),
    ("collaboration", "linked_artist"), ("founder", "linked_artist"), ("supporting musician", "linked_artist"),
    ("instrumental supporting musician", "linked_artist")])
def test_an_artist_musicbrainz_connects_with_the_credit_leaves_no_doubt(kind, signal):
    result = _resolved(_harbour(links=[("teacher", "Ben Ash"), (kind, "Orin Vale")]))
    assert signal in result["signals"] and _marker(result) == (None, None)
    # The release still says nothing of who the local artist is, and only the same act's name is another name of it.
    assert "artist_differs" in result["signals"]
    assert [name["name"] for name in result.get("artist_names") or []] == (
        ["Amberline"] if signal == "related_artist" else [])


@pytest.mark.parametrize("linked", [
    {"links": [("teacher", "Orin Vale")]}, {"links": [("member of band", "Ben Ash")]}, {"aliases": ["Orin"]},
    {"makers": [("engineer", "Orin Vale")]}, {"makers": [("composer", "Ben Ash")]}])
def test_another_relationship_or_another_name_connects_nothing(linked):
    assert _marker(_resolved(_harbour(**linked))) == IN_DOUBT


def test_who_composed_or_performed_the_songs_is_connected_with_the_release():
    for kind in ("composer", "performer", "vocal"):
        result = _resolved(_harbour(makers=[(kind, "Orin Vale")]))
        assert "linked_artist" in result["signals"] and _marker(result) == (None, None)


def test_a_link_removes_only_the_doubt_about_the_credit():
    linked = {"artist_differs", "linked_artist", "track_list", "track_count"}
    assert certainty_marker("release", linked) == (None, None)
    assert certainty_marker("release", linked | {"headed_works", "durations"}) == (None, None)
    assert certainty_marker("release", linked | {"incomplete"}) == ("cautious", ["incomplete"])


class _Links:
    """The links of artists by id, counting what is asked."""

    def __init__(self, **links):
        self.links, self.asked = links, []

    def call(self, method, mbid):
        self.asked.append((method, mbid))
        return {"aliases": [], "related": self.links.get(mbid, [])}


def _credited(mbid="band", track_mbid="band"):
    return {"id": "release", "artist_credit": [{"name": "Amberline", "artist_mbid": mbid}], "media": [
        {"tracks": [{"title": "Copper Tide", "artist_credit": [{"name": "x", "artist_mbid": track_mbid}]}]}]}


def test_a_known_artist_is_read_from_the_release_then_by_its_own_links_and_never_asked_more_than_three_times():
    mirror = _Links()
    assert _connection("Orin Vale", "local", _credited(track_mbid="local"), mirror) == ({"track_artist"}, [])
    assert mirror.asked == []
    mirror = _Links(local=[{"type": "member of band", "mbid": "band", "name": "Amberline"}])
    assert _connection("Orin Vale", "local", _credited(), mirror) == (
        {"related_artist"}, [{"name": "Amberline", "kind": "member_of", "mbid": "band"}])
    assert mirror.asked == [("artist_links", "local")]
    mirror = _Links()
    assert _connection("Orin Vale", "local", _credited(), mirror) == ({"credit_unproven"}, [])
    assert mirror.asked == [("artist_links", "local"), ("artist_links", "band"), ("release_people", "release")]


def test_an_artist_that_could_not_be_asked_about_is_asked_again_and_not_guessed():
    class Spent:
        def call(self, *_args):
            return None

    assert _connection("Orin Vale", "local", _credited(), Spent()) is None


def test_a_tag_that_names_no_artist_is_no_other_artist():
    result = _resolved(_harbour(), artist="Original Soundtrack")
    assert "no_artist_named" in result["signals"] and _marker(result) == (None, None)


def test_the_client_reads_the_relationships_of_a_release_its_recordings_and_their_works():
    def person(kind, number):
        return {"type": kind, "artist": {"id": _mbid(number), "name": f"Person {number}"}}

    asked = []

    def get_json(url, _agent, **_options):
        asked.append(url)
        return {"relations": [person("performer", 1), {"type": "part of", "series": {"id": "x"}}], "media": [
            {"tracks": [{"recording": {"relations": [
                person("vocal", 2), {"type": "performance", "work": {"relations": [person("composer", 3)]}}]}}]}]}, OK

    client = MusicBrainzClient(base_url="http://mirror.test/ws/2", user_agent="Test", get_json=get_json)
    found = client.release_people(_mbid(9))
    assert [(link["type"], link["name"]) for link in found["related"]] == [
        ("performer", "Person 1"), ("vocal", "Person 2"), ("composer", "Person 3")]
    assert len(asked) == 1


# One shared word ------------------------------------------------------------------------------------------

OTHER_SONGS = ("Oak Private Tape", "Winter Rehearsal", "Paper Moon Sketch", "Ash and Ember")


@pytest.mark.parametrize("album", ["Harbour", "Harbour Nights", "The Old Harbour Sessions"])
def test_a_title_or_a_word_of_it_never_matches_other_songs_of_another_artist(album):
    result = _resolved(_harbour(HARBOUR), OTHER_SONGS, album=album, seconds=95)
    assert (result["state"], result["release_mbid"], result["release_group_mbid"]) == ("unresolved", None, None)


@pytest.mark.parametrize("folder", ["Harbour", "Harbour Nights"])
def test_a_folder_sharing_a_word_with_a_release_never_takes_its_names(folder):
    songs = _folder(f"New/Orin Vale - {folder}", *(
        f"{place:02d} - {title}.flac" for place, title in enumerate(OTHER_SONGS, start=1)), seconds=95)
    classification, decision = match_folder(songs, _harbour(HARBOUR).client())
    assert (classification, decision["state"]) == ("complete", "none")


@pytest.mark.parametrize("title", ["Harbour", "Harbour Nights"])
def test_discogs_never_matches_an_album_by_a_word_of_its_title(title):
    from music_app.services.discogs_metadata import DiscogsMetadataClient
    from music_app.services.musicbrainz_album_discogs_lookup import lookup_album

    def get_json(path, _params):
        if path == "/database/search":
            return {"results": [{"id": 600, "title": "Amberline - Harbour"}]}
        return {"title": "Harbour", "year": 2026, "identifiers": [], "artists": [{"id": 9, "name": "Amberline", "join": ""}],
                "tracklist": [{"position": str(place), "type_": "track", "title": song,
                               "duration": f"{seconds // 60}:{seconds % 60:02d}"}
                              for place, (song, seconds) in enumerate(_songs(HARBOUR), start=1)]}

    album = {"id": 7, "title": title, "year": 2026, "local_name": "Orin Vale", "canonical_name": None, "tracks": [
        {"title": song, "duration_seconds": seconds, "disc_number": 1, "track_number": place}
        for place, (song, seconds) in enumerate(_songs(OTHER_SONGS, 95), start=1)]}
    assert lookup_album(album, discogs=DiscogsMetadataClient(get_json))["classification"] == "not_found"
