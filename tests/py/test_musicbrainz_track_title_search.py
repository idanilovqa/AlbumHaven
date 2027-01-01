"""An album no release title matches, found by searching a few of its track titles among the
artist's recordings on releases of its length: an untitled bootleg of a long discography,
whose release lies beyond the browsed pages. Nothing calls MusicBrainz."""
from __future__ import annotations

import urllib.parse

from music_app.services.musicbrainz_client import MusicBrainzClient
from music_app.services.musicbrainz_enrichment import _match_by_track_titles, held_names

ARTIST = "5d1b7e2a-0c4f-4a8e-9b1c-0000000000a1"
WANTED = "5d1b7e2a-0c4f-4a8e-9b1c-0000000000b1"
OTHER = "5d1b7e2a-0c4f-4a8e-9b1c-0000000000b2"
GROUP = "5d1b7e2a-0c4f-4a8e-9b1c-0000000000c1"
NAMES = ("Ada North",)
SONGS = [("Glass Lantern (Ada North Band)", 241), ("Cold Harbour (Ada North)", 318),
         ("Ninth Wave (Ada North)", 205), ("Low Orbit (Ada North)", 277), ("Salt Road (Ada North)", 263)]


class Mirror:
    def __init__(self, found, releases):
        self.found, self.releases, self.calls, self.remaining = found, releases, [], 80

    def call(self, method, *args, **kwargs):
        self.calls.append((method, args[0], kwargs.get("track_count")))
        self.remaining -= 1
        if method == "search_recordings":
            ids = self.found.get(args[0], [])
            return {"classification": "complete" if ids else "not_found",
                    "recordings": [{"id": None, "title": args[0], "artist_mbids": [ARTIST], "release_mbids": ids}]}
        return {"classification": "complete", "release": self.releases[args[0]]}


def _release(release_id, songs):
    return {"id": release_id, "title": "Best Of The Coast", "date": "1995", "release_group_id": GROUP,
            "media": [{"position": 1, "format": "CD", "track_count": len(songs), "tracks": [
                {"position": number, "title": title, "length": seconds * 1000}
                for number, (title, seconds) in enumerate(songs, start=1)]}]}


def _bare(songs=SONGS):
    return [(title.rsplit(" (", 1)[0], seconds) for title, seconds in songs]


def _album(title="Harbour Soundboard", songs=SONGS):
    return {"id": 1, "title": title, "year": None, "tracks": [
        {"title": song, "duration_seconds": seconds, "disc_number": None, "track_number": number}
        for number, (song, seconds) in enumerate(songs, start=1)]}


def _open():
    return {"title": None, "group": None, "remote": {}, "signals": set(), "level": None, "release_id": None,
            "disc": None, "alternatives": []}


def _candidate(albums=1):
    return {"mbid": ARTIST, "albums": [_open() for _ in range(albums)],
            "release_browse": []}


def test_an_untitled_album_is_found_by_a_few_of_its_track_titles():
    mirror = Mirror({"Cold Harbour": [WANTED, OTHER], "Ninth Wave": [WANTED], "Low Orbit": [WANTED],
                     "Salt Road": [WANTED]},
                    {WANTED: _release(WANTED, _bare())})
    candidate = _candidate()

    _match_by_track_titles(candidate, [_album()], mirror, NAMES)

    evidence = candidate["albums"][0]
    assert (evidence["release_id"], evidence["group"]["id"], evidence["level"]) == (WANTED, GROUP, "strong")
    searches = [call for call in mirror.calls if call[0] == "search_recordings"]
    assert len(searches) <= 3 and all(call[2] == 5 for call in searches), "a few titles, on releases of its length"
    assert "Glass Lantern" not in {call[1] for call in searches}, "a title crediting another name is searched last"
    assert [call for call in mirror.calls if call[0] == "lookup_release_tracklist"] == [
        ("lookup_release_tracklist", WANTED, None)]


def test_a_release_whose_tracks_differ_is_never_chosen():
    differing = [(f"Other {number}", 200 + number) for number in range(5)]
    mirror = Mirror({"Cold Harbour": [WANTED], "Ninth Wave": [WANTED], "Low Orbit": [WANTED]},
                    {WANTED: _release(WANTED, differing)})
    candidate = _candidate()

    _match_by_track_titles(candidate, [_album()], mirror, NAMES)

    assert candidate["albums"][0]["level"] is None


def test_a_release_only_one_title_finds_is_never_fetched():
    mirror = Mirror({"Cold Harbour": [WANTED], "Ninth Wave": [OTHER]}, {})
    candidate = _candidate()

    _match_by_track_titles(candidate, [_album()], mirror, NAMES)

    assert candidate["albums"][0]["level"] is None
    assert all(call[0] == "search_recordings" for call in mirror.calls)


def test_an_album_matched_by_its_title_is_never_searched_and_two_albums_a_job_are():
    mirror = Mirror({}, {})
    candidate = _candidate(albums=4)
    candidate["albums"][0] = {**_open(), "title": "exact", "level": "strong", "signals": {"track_list"}}

    _match_by_track_titles(candidate, [_album(f"Bootleg {index}") for index in range(4)], mirror, NAMES)

    searched = {call[1] for call in mirror.calls}
    assert len(mirror.calls) == 2 * 3 * 2 and len(searched) == 3, \
        "albums 1 and 2, three titles each, among the artist's recordings, then by a name holding its own; " \
        "a two-word name holds no name of two words or more, so nothing is searched by one it holds"


def test_a_recording_search_can_be_limited_to_releases_of_one_length():
    client = MusicBrainzClient(base_url="http://mirror.invalid/ws/2", user_agent="test")
    asked = []
    client.get_json = lambda url, _agent: (asked.append(url) or ({"recordings": []}, {}))

    client.search_recordings("Cold Harbour", [ARTIST], track_count=12)

    query = urllib.parse.parse_qs(urllib.parse.urlsplit(asked[0]).query)["query"][0]
    assert query == f'recording:"Cold Harbour" AND (arid:{ARTIST}) AND tracks:12'


def test_an_album_a_partly_titled_release_with_other_tracks_left_undecided_is_searched():
    mirror = Mirror({"Cold Harbour": [WANTED], "Ninth Wave": [WANTED], "Low Orbit": [WANTED]},
                    {WANTED: _release(WANTED, _bare())})
    candidate = _candidate()
    candidate["albums"][0] = {**_open(), "title": "partial", "signals": {"tracks_differ"}}

    _match_by_track_titles(candidate, [_album()], mirror, NAMES)

    assert (candidate["albums"][0]["release_id"], candidate["albums"][0]["level"]) == (WANTED, "strong")


def test_a_recording_limited_to_one_length_names_only_its_releases_of_that_length():
    client = MusicBrainzClient(base_url="http://mirror.invalid/ws/2", user_agent="test")
    client.get_json = lambda _url, _agent: ({"recordings": [{"id": GROUP, "title": "Cold Harbour", "releases": [
        {"id": WANTED, "track-count": 12}, {"id": OTHER, "track-count": 30}]}]}, {})

    found = client.search_recordings("Cold Harbour", [ARTIST], track_count=12)

    assert found["recordings"][0]["release_mbids"] == [WANTED]


def test_a_title_led_by_its_own_track_number_is_searched_without_it():
    from music_app.services.musicbrainz_enrichment import _searched_titles

    album = _album()
    for track in album["tracks"]:
        track["title"] = f"{track['track_number']:02d}. {track['title']}"
    album["tracks"][4]["title"] = "1999 Salt Road (Ada North)"
    searched = _searched_titles(album, NAMES)
    assert "Cold Harbour" in searched and not any(title[:1].isdigit() and ". " in title for title in searched)
    assert "Salt Road" not in searched, "a number that is not the track's own stays part of its title"


class CreditMirror(Mirror):
    """Nothing among the artist's own recordings; a search by credited name finds ``credited``'s."""

    def __init__(self, credited, found, releases):
        super().__init__(found, releases)
        self.credited = credited

    def call(self, method, *args, **kwargs):
        if method == "search_recordings":
            self.calls.append((method, args[0], kwargs.get("credit_name")))
            self.remaining -= 1
            ids = self.found.get(args[0], []) if kwargs.get("credit_name") else []
            return {"classification": "complete" if ids else "not_found", "recordings": [
                {"id": None, "title": args[0], "artist_mbids": [OTHER], "artist_names": [self.credited],
                 "release_mbids": ids}] if ids else []}
        return super().call(method, *args, **kwargs)


_FOUND = {"Cold Harbour": [WANTED], "Ninth Wave": [WANTED], "Low Orbit": [WANTED]}


def test_a_release_of_an_artist_whose_name_contains_the_local_one_decides_on_strong_tracks_and_is_flagged():
    mirror = CreditMirror("Acoustic Ada North", _FOUND, {WANTED: _release(WANTED, _bare())})
    candidate = _candidate()

    _match_by_track_titles(candidate, [_album()], mirror, NAMES)

    evidence = candidate["albums"][0]
    assert (evidence["release_id"], evidence["level"]) == (WANTED, "strong")
    assert "artist_differs" in evidence["signals"], "another artist's release says nothing of who this artist is"
    assert {call[2] for call in mirror.calls if call[0] == "search_recordings"} == {None, "Ada North"}


def test_a_contained_name_with_a_weak_track_match_or_an_unrelated_name_decides_nothing():
    stretched = [(title, seconds + 40) for title, seconds in _bare()]
    weak = CreditMirror("Acoustic Ada North", _FOUND, {WANTED: _release(WANTED, stretched)})
    candidate = _candidate()
    _match_by_track_titles(candidate, [_album()], weak, NAMES)
    assert candidate["albums"][0]["level"] is None, "the same titles at other lengths are not a strong match"

    for credited in ("Ada Northwind", "Bella North", "Ada North"):
        mirror = CreditMirror(credited, _FOUND, {WANTED: _release(WANTED, _bare())})
        candidate = _candidate()
        _match_by_track_titles(candidate, [_album()], mirror, NAMES)
        assert candidate["albums"][0]["level"] is None, f"{credited!r} does not contain the whole local name"


def test_a_recording_search_by_credited_name_reads_each_credited_artists_name():
    client = MusicBrainzClient(base_url="http://mirror.invalid/ws/2", user_agent="test")
    asked = []
    client.get_json = lambda url, _agent: (asked.append(url) or ({"recordings": [{"id": GROUP, "title": "Cold Harbour",
        "artist-credit": [{"name": "AN Acoustic", "artist": {"id": OTHER, "name": "Acoustic Ada North"}}],
        "releases": [{"id": WANTED, "track-count": 5}]}]}, {}))

    found = client.search_recordings("Cold Harbour", [], credit_name="Ada North", track_count=5)

    query = urllib.parse.parse_qs(urllib.parse.urlsplit(asked[0]).query)["query"][0]
    assert query == 'recording:"Cold Harbour" AND artist:"Ada North" AND tracks:5'
    assert found["recordings"][0]["artist_names"] == ["Acoustic Ada North"]


class WithinMirror(CreditMirror):
    """Nothing by the artist's recordings or by a name holding the local one; a search by the local
    name's words finds ``credited``'s recordings."""

    def call(self, method, *args, **kwargs):
        if method == "search_recordings" and not kwargs.get("credit_within"):
            self.calls.append((method, args[0], kwargs.get("credit_name")))
            self.remaining -= 1
            return {"classification": "not_found", "recordings": []}
        if method == "search_recordings":
            self.calls.append((method, args[0], ("within", kwargs.get("credit_within"))))
        return super().call(method, *args, **{key: value for key, value in kwargs.items() if key != "credit_within"})


def test_a_release_of_an_artist_whose_name_the_local_one_holds_decides_on_strong_tracks_and_is_flagged():
    """The other direction: the local credit "Ada North Quartet" holds the credited "Ada North"."""
    names = ("Ada North Quartet",)
    mirror = WithinMirror("Ada North", _FOUND, {WANTED: _release(WANTED, _bare())})
    candidate = _candidate()

    _match_by_track_titles(candidate, [_album()], mirror, names)

    evidence = candidate["albums"][0]
    assert (evidence["release_id"], evidence["level"]) == (WANTED, "strong")
    assert "artist_differs" in evidence["signals"]
    # Searched by the names the local one can hold, as phrases: a search by its loose words is too broad
    # for MusicBrainz to answer.
    assert ("within", ("Ada North", "North Quartet")) in {call[2] for call in mirror.calls
                                                          if call[0] == "search_recordings"}


def test_the_names_a_local_name_can_hold_are_its_participants_or_its_runs_of_two_words_or_more():
    assert held_names("Ada North & Bella Shore") == ("Ada North", "Bella Shore")
    assert held_names("Ada North Quartet") == ("Ada North", "North Quartet")
    assert held_names("Ada North (Quartet)") == ("Ada North", "North Quartet")
    assert held_names("Ada Quartet") == ()


def test_a_name_the_local_one_holds_with_weak_tracks_or_a_name_it_does_not_hold_decides_nothing():
    names = ("Ada North Quartet",)
    stretched = [(title, seconds + 40) for title, seconds in _bare()]
    candidate = _candidate()
    _match_by_track_titles(candidate, [_album()], WithinMirror("Ada North", _FOUND, {WANTED: _release(WANTED, stretched)}),
                           names)
    assert candidate["albums"][0]["level"] is None, "the same titles at other lengths are not a strong match"
    for credited in ("Ada Nor", "North Quartet Ada", "Bella North Quartet"):
        candidate = _candidate()
        _match_by_track_titles(candidate, [_album()], WithinMirror(credited, _FOUND, {WANTED: _release(WANTED, _bare())}),
                               names)
        assert candidate["albums"][0]["level"] is None, f"{credited!r} is not held whole by the local name"


def test_a_recording_search_by_the_words_of_a_credited_name():
    client = MusicBrainzClient(base_url="http://mirror.invalid/ws/2", user_agent="test")
    asked = []
    client.get_json = lambda url, _agent: (asked.append(url) or ({"recordings": []}, {}))

    client.search_recordings("Cold Harbour", [], credit_name="Ada North Quartet",
                             credit_within=("Ada North", "North Quartet"), track_count=5)

    query = urllib.parse.parse_qs(urllib.parse.urlsplit(asked[0]).query)["query"][0]
    assert query == 'recording:"Cold Harbour" AND artist:("Ada North" OR "North Quartet") AND tracks:5'


def test_a_recording_can_be_searched_by_the_release_it_is_on():
    client = MusicBrainzClient(base_url="http://mirror.invalid/ws/2", user_agent="test")
    asked = []
    client.get_json = lambda url, _agent: (asked.append(url) or ({"recordings": []}, {}))

    client.search_recordings("Cold Harbour", [], on_release="Salt Roads")

    query = urllib.parse.parse_qs(urllib.parse.urlsplit(asked[0]).query)["query"][0]
    assert query == 'recording:"Cold Harbour" AND release:"Salt Roads"'
