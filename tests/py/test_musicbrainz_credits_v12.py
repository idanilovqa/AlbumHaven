"""Releases credited otherwise that are still the album, and their track artists in the tags (matcher 12).

Another artist's release found by title is the album's when its songs are the same recordings: from five songs,
every title agrees in place (a title inside the other counts) but at most one whose length agrees, and the
lengths agree as the "durations" rule has it (within 3 s or 3 %). A release credited to the artist's band or
member, or a compilation listing the artist among its track artists, is the artist's. An album tagged Various
Artists compares every release titled like it and prefers one whose lengths agree. A split album keeps an album
artist naming every track artist, each track taking its own; a release track titled "[unknown]" leaves the local
title. Hand-built tracklists; nothing calls MusicBrainz.
"""
from __future__ import annotations

from music_app.services.musicbrainz_client import MusicBrainzClient
from music_app.services.musicbrainz_correction_kinds import compare_album
from music_app.services.musicbrainz_release_identity import (
    _credited_release,
    _other_artists_release,
    credited_elsewhere_accepted,
)
from music_app.services.musicbrainz_track_order import same_recordings
from tests.py.musicbrainz_test_mirror import OK

TITLES = ["Copper Field", "Ember Road", "Quiet Hollow", "Glass Pier", "Salt Wind", "Ivy Court"]
SECONDS = [245, 325, 279, 275, 209, 331]


def _local(titles=TITLES, seconds=SECONDS):
    return [{"title": title, "duration_seconds": length, "disc_number": 1, "track_number": number}
            for number, (title, length) in enumerate(zip(titles, seconds), start=1)]


def _remote(titles=TITLES, seconds=SECONDS):
    return [{"position": number, "title": title, "length": length * 1000}
            for number, (title, length) in enumerate(zip(titles, seconds), start=1)]


def test_lengths_a_few_seconds_off_are_the_same_recordings():
    assert same_recordings(_local(), _remote(seconds=[246, 331, 280, 278, 215, 331]))


def test_titles_with_performers_and_bonus_marks_and_one_renamed_track_are_the_same_recordings():
    local = _local(["Copper Field (Ada & Ben)", "[Bonus] Tribute - Ember Road (Ada North)", "Quiet Hollow",
                    "Glass Pier Live With Ada, Ben & Cal", "Salt Wind", "Ivy Court"])
    remote = _remote(["Copper Field", "Ember Road", "Quiet Hollow", "Glass Pier Live With Ada & Ben (Crowd)",
                      "Salt Wind", "Ivy Court"])
    assert same_recordings(local, remote)


def test_two_renamed_tracks_a_length_past_tolerance_or_a_short_list_are_not():
    two_renamed = _local(["Night Ferry", "Last Lantern", *TITLES[2:]])
    assert not same_recordings(two_renamed, _remote())
    assert not same_recordings(_local(), _remote(seconds=[245, 325, 279, 275, 209, 360]))
    assert not same_recordings(_local(TITLES[:4], SECONDS[:4]), _remote(TITLES[:4], [246, 331, 280, 278]))


class _Tracklists:
    def __init__(self, tracks):
        self.tracks = tracks

    def call(self, method, *args, **kwargs):
        assert method == "lookup_release_tracklist"
        return {"release": {"id": args[0], "media": [{"position": 1, "tracks": self.tracks}],
                            "artist_credit": [{"name": "Vela Coast", "artist_mbid": "a-1"}]}}


def test_another_artists_release_with_lengths_a_few_seconds_off_decides_flagged_as_credited_elsewhere():
    album = {"id": 7, "title": "Vela Coast", "year": 1999, "tracks": _local()}
    release = {"id": "r-1", "release_group_id": "g-1", "date": "1999", "title": "Vela Coast"}
    decided, full = _other_artists_release(album, [(release, "exact")],
                                           _Tracklists(_remote(seconds=[246, 331, 280, 278, 215, 331])))
    assert (decided["state"], full["id"]) == ("release", "r-1")
    assert "artist_differs" in decided["signals"]


# A release credited to the artist's band or member, or listing the artist among its track artists ----------


SINGER, BAND, STRANGER = ("6a1f0c3a-7b2e-4c11-9a40-0000000000a1", "6a1f0c3a-7b2e-4c11-9a40-0000000000b1",
                          "6a1f0c3a-7b2e-4c11-9a40-0000000000c1")


class _Calls:
    """The release worker's mirror over a client answering one artist's relationships."""

    def __init__(self):
        self.urls = []

        def get_json(url, _agent, **_kwargs):
            self.urls.append(url)
            assert f"/artist/{SINGER}" in url and "artist-rels" in url
            return {"id": SINGER, "name": "Ada Vale", "relations": [
                {"type": "member of band", "direction": "forward", "artist": {"id": BAND, "name": "Harbour Kings"}},
                {"type": "teacher", "direction": "forward", "artist": {"id": STRANGER, "name": "Ben Ash"}}]}, OK

        self.client = MusicBrainzClient(base_url="http://127.0.0.1:5050/ws/2", user_agent="Test", get_json=get_json)

    def call(self, method, *args, accept=("complete", "not_found"), **kwargs):
        result = getattr(self.client, method)(*args, **kwargs)
        assert result["classification"] in accept
        return result


def _release(credit_mbid, track_mbids=()):
    return {"id": "r-1", "artist_credit": [{"name": "x", "artist_mbid": credit_mbid}],
            "media": [{"position": 1, "tracks": [{"title": "Copper Field",
                                                  "artist_credit": [{"name": "y", "artist_mbid": mbid}]}
                                                 for mbid in track_mbids]}]}


def test_a_release_credited_to_the_artists_band_is_accepted_and_marked_as_its_other_name():
    calls, relations = _Calls(), {}
    found = {"state": "release", "signals": ["artist_differs", "track_list"]}
    assert credited_elsewhere_accepted(found, _release(BAND), "Ada Vale", SINGER, calls, relations) == (
        {"related_artist"}, [{"name": "x", "kind": "member_of", "mbid": BAND}])
    # Its relationships are asked once per job.
    credited_elsewhere_accepted(found, _release(BAND), "Ada Vale", SINGER, calls, relations)
    assert len(calls.urls) == 1


def test_another_relationship_or_an_unrelated_credit_is_not_accepted():
    found = {"state": "release", "signals": ["artist_differs", "track_list"]}
    assert credited_elsewhere_accepted(found, _release(STRANGER), "Ada Vale", SINGER, _Calls(), {}) is None


def test_a_compilation_listing_the_artist_among_its_track_artists_is_accepted():
    found = {"state": "release", "signals": ["artist_differs", "track_list"]}
    release = _release("89ad4ac3-39f7-470e-963a-56509c546377", [STRANGER, SINGER, STRANGER])
    assert credited_elsewhere_accepted(found, release, "Ada Vale", SINGER, _Calls(), {}) == ({"track_artist"}, [])


def test_the_artists_own_release_needs_no_check():
    found = {"state": "release", "signals": ["track_list"]}
    calls = _Calls()
    assert credited_elsewhere_accepted(found, _release(SINGER), "Ada Vale", SINGER, calls, {}) == (set(), [])
    assert calls.urls == []


# An album tagged "Various Artists" ------------------------------------------------------------------------

class _Searches:
    """A compilation credited to Various Artists with other songs, and the album's own release credited to its
    artist under a near title, found by the title searches."""

    VARIOUS = {"id": "r-va", "release_group_id": "g-va", "title": "Lantern Roads", "date": "2001", "track_count": 6,
               "credits": [{"name": "Various Artists", "artist_name": "Various Artists"}]}
    OWN = {"id": "r-own", "release_group_id": "g-own", "title": "Lantern Roads II", "date": "2001", "track_count": 6,
           "credits": [{"name": "Harbour Kings", "artist_name": "Harbour Kings"}]}

    def __init__(self):
        self.looked_up = []

    def call(self, method, *args, **kwargs):
        if method == "search_releases":
            return {"releases": [self.VARIOUS] + ([] if kwargs.get("credit_name") else [self.OWN])}
        if method == "search_release_groups":
            return {"release_groups": []}
        assert method == "lookup_release_tracklist"
        self.looked_up.append(args[0])
        tracks = _remote() if args[0] == "r-own" else _remote([f"Other Song {n}" for n in range(6)], [190] * 6)
        return {"release": {"id": args[0], "media": [{"position": 1, "tracks": tracks}],
                            "artist_credit": [{"name": "x", "artist_mbid": "a-1"}]}}


def test_a_various_artists_album_compares_every_titled_release_not_only_those_credited_to_various_artists():
    album = {"id": 9, "title": "Lantern Roads", "year": 2001, "tracks": _local()}
    mirror = _Searches()
    decided, release = _credited_release(album, "Various Artists", mirror)
    assert (decided["state"], release["id"]) == ("release", "r-own")
    # "Various Artists" names no artist: the release's own credit is no other artist's.
    assert "artist_differs" not in decided["signals"]


class _TwoEditions(_Searches):
    """A promotional compilation with the same songs but two lengths well off, found first, and the artist's own
    edition whose lengths all agree."""

    OWN = {**_Searches.OWN, "title": "Lantern Roads"}
    VARIOUS = {**_Searches.VARIOUS, "title": "Lantern Roads"}

    def call(self, method, *args, **kwargs):
        if method != "lookup_release_tracklist":
            return super().call(method, *args, **kwargs)
        self.looked_up.append(args[0])
        seconds = SECONDS if args[0] == "r-own" else [*SECONDS[:4], SECONDS[4] + 12, SECONDS[5] + 12]
        return {"release": {"id": args[0], "media": [{"position": 1, "tracks": _remote(seconds=seconds)}],
                            "artist_credit": [{"name": "x", "artist_mbid": "a-1"}]}}


def test_a_release_certain_on_its_titles_alone_gives_way_to_one_whose_lengths_agree_too():
    album = {"id": 9, "title": "Lantern Roads", "year": 2001, "tracks": _local()}
    decided, release = _credited_release(album, "Various Artists", _TwoEditions())
    assert release["id"] == "r-own" and "durations" in decided["signals"]


# The release's track artists in the proposed tags -----------------------------------------------------------

def _split_album(album_artist):
    credit = [{"name": "Ada North", "artist_name": "Ada North"}]
    album = {"title": "Two Shores", "artist_name": album_artist, "release_title": "Two Shores",
             "release_credit": "Ada North", "release_credit_parts": credit,
             "pairing": {"match_quality": "order_exact", "pairing": {}},
             "media": [{"position": 1, "tracks": [
                 {"position": 1, "title": "Copper Field", "artist_credit": [{"name": "Ada North"}]},
                 {"position": 2, "title": "Ember Road", "artist_credit": [{"name": "Ben South"}]}]}],
             "tracks": [{"disc_number": 1, "track_number": number, "title": title, "artist": album_artist}
                        for number, title in enumerate(["Copper Field", "Ember Road"], start=1)]}
    return [(row["field"], row["track_number"], row["proposed_value"]) for row in compare_album(album)["rows"]]


def test_a_split_album_keeps_its_album_artist_naming_every_track_artist_and_tracks_take_their_own():
    rows = _split_album("Ada North / Ben South")
    assert not [row for row in rows if row[0] == "album_artist"]
    assert ("artist", 1, "Ada North") in rows and ("artist", 2, "Ben South") in rows


def test_an_album_artist_naming_others_than_the_track_artists_is_still_proposed():
    assert ("album_artist", 0, "Ada North") in _split_album("Ada North / Cal West")


def test_a_release_track_titled_unknown_leaves_the_local_title():
    album = {"title": "Steppe", "artist_name": "Ada North", "release_title": "Steppe", "release_credit": "Ada North",
             "pairing": {"match_quality": "order_exact", "pairing": {}},
             "media": [{"position": 1, "tracks": [
                 {"position": 1, "title": "Copper Field", "artist_credit": [{"name": "Ada North"}]},
                 {"position": 2, "title": "[unknown]", "artist_credit": [{"name": "Ada North"}]}]}],
             "tracks": [{"disc_number": 1, "track_number": 1, "title": "Copper Field", "artist": "Ada North"},
                        {"disc_number": 1, "track_number": 2, "title": "Steppe - Extra Track", "artist": "Ada North"}]}
    assert compare_album(album)["rows"] == []
