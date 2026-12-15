"""LOCAL EXTRAS: songs an album's release lacks are searched on their own, per folder."""
from __future__ import annotations

import pytest

from music_app.services.musicbrainz_leftovers import MAX_SEARCHES, album_leftovers

NOW = "2026-12-13T00:00:00+00:00"
ARTIST = "00000000-0000-4000-8000-0000000000a1"
GROUP = "00000000-0000-4000-8000-0000000000b1"
RELEASE = "00000000-0000-4000-8000-0000000000c1"
EDITION = "00000000-0000-4000-8000-0000000000c2"
EP = "00000000-0000-4000-8000-0000000000c3"
MAIN = [("Opening", 200), ("Closing", 300)]
EXTRA = [("Bonus One", 180), ("Bonus Two", 190)]


def _album(extra=EXTRA, folder="Cedar/Bonus"):
    tracks = [{"id": n, "title": t, "duration_seconds": s, "disc_number": 1, "track_number": n, "folder": "Cedar"}
              for n, (t, s) in enumerate(MAIN, start=1)]
    tracks += [{"id": 10 + n, "title": t, "duration_seconds": s, "disc_number": 2, "track_number": n,
                "folder": folder} for n, (t, s) in enumerate(extra, start=1)]
    return {"id": 1, "title": "Cedar", "tracks": tracks}


def _medium(position, songs):
    return {"position": position, "tracks": [{"position": n, "title": t, "length": s * 1000}
                                             for n, (t, s) in enumerate(songs, start=1)]}


MATCHED = {"id": RELEASE, "release_group_id": GROUP, "media": [_medium(1, MAIN)]}


class Mirror:
    def __init__(self, releases, *, on=(EDITION,), budget=100, failing=False):
        self.releases, self.on, self.remaining, self.failing, self.calls = releases, on, budget, failing, []

    def call(self, method, *args, **kwargs):
        if self.remaining <= 0:
            return None
        self.remaining -= 1
        self.calls.append(method)
        if self.failing:
            return None
        if method == "search_recordings":
            title = args[0]
            return {"classification": "complete", "recordings": [
                {"id": "r", "title": title, "artist_mbids": [ARTIST], "release_mbids": [RELEASE, *self.on]}]}
        assert method == "lookup_release_tracklist"
        release = self.releases.get(args[0])
        return {"classification": "complete" if release else "not_found", "release": release}


def _sets(mirror, album=None):
    return [(entry["folder"], entry["outcome"], entry.get("release_mbid"), entry.get("disc_position"),
             entry["track_ids"]) for entry in album_leftovers(album or _album(), MATCHED, [ARTIST], mirror,
                                                              observed_at=NOW)]


def test_an_album_whose_songs_all_pair_has_no_leftovers():
    album = _album(extra=[])
    assert album_leftovers(album, MATCHED, [ARTIST], Mirror({}), observed_at=NOW) == []


def test_another_edition_holding_the_songs_as_a_disc_takes_them_as_that_disc():
    edition = {"id": EDITION, "release_group_id": GROUP, "media": [_medium(1, MAIN), _medium(2, EXTRA)]}
    assert _sets(Mirror({EDITION: edition})) == [("Cedar/Bonus", "edition_disc", EDITION, 2, [11, 12])]


def test_a_release_with_exactly_those_songs_is_their_own_release():
    ep = {"id": EP, "release_group_id": "00000000-0000-4000-8000-0000000000b9", "media": [_medium(1, EXTRA)]}
    assert _sets(Mirror({EP: ep}, on=(EP,))) == [("Cedar/Bonus", "own_release", EP, None, [11, 12])]


def test_songs_found_on_no_release_with_that_tracklist_stay_as_local_extras():
    other = {"id": EP, "release_group_id": "g", "media": [_medium(1, [*EXTRA, ("Third", 100)])]}
    assert _sets(Mirror({EP: other}, on=(EP,))) == [("Cedar/Bonus", "none", None, None, [11, 12])]


def test_an_unanswered_search_leaves_the_set_waiting():
    assert _sets(Mirror({}, failing=True)) == [("Cedar/Bonus", "waiting", None, None, [11, 12])]


def test_past_the_search_cap_a_set_waits():
    many = [(f"Song {n}", 100 + n) for n in range(MAX_SEARCHES + 1)]
    mirror = Mirror({})
    assert _sets(mirror, _album(extra=many))[0][1] == "waiting"
    assert mirror.calls == []


@pytest.mark.parametrize("folders, expected", [
    (("Cedar/Bonus", "Cedar/Bonus"), ["Cedar/Bonus"]), (("Cedar/A", "Cedar/B"), ["Cedar/A", "Cedar/B"])])
def test_leftover_songs_are_grouped_by_their_folder(folders, expected):
    album = _album()
    for track, folder in zip(album["tracks"][2:], folders):
        track["folder"] = folder
    assert [entry[0] for entry in _sets(Mirror({}), album)] == expected


def test_while_the_pairing_is_ambiguous_the_unpaired_songs_wait():
    album = _album(extra=[])
    # Two songs fitting no release track's length or title: unclear, never another edition's.
    album["tracks"][1].update(title="Unknown 2", duration_seconds=400)
    album["tracks"].append({"id": 21, "title": "Unknown 3", "duration_seconds": 401, "disc_number": 1,
                            "track_number": 3, "folder": "Cedar"})
    matched = {**MATCHED, "media": [_medium(1, [("Opening", 200), ("Closing", 301), ("Encore", 300)])]}
    mirror = Mirror({})
    entries = album_leftovers(album, matched, [ARTIST], mirror, observed_at=NOW)
    assert [(entry["outcome"], entry["track_ids"]) for entry in entries] == [("waiting", [2, 21])]
    assert mirror.calls == []


class Client:
    """The client the resolver's per-album leftover budget wraps."""

    def __init__(self, *, rate_limited=False):
        self.rate_limited = rate_limited

    def get_json(self, *args, **kwargs):
        return None, {}

    def search_recordings(self, title, artists):
        if self.rate_limited:
            return {"classification": "rate_limited", "recordings": []}
        return {"classification": "complete", "recordings": [
            {"id": "r", "title": title, "artist_mbids": artists, "release_mbids": [EDITION]}]}

    def lookup_release_tracklist(self, mbid):
        return {"classification": "complete", "release": {
            "id": EDITION, "release_group_id": GROUP, "media": [_medium(1, MAIN), _medium(2, EXTRA)]}}


@pytest.mark.parametrize("rate_limited, outcome", [(False, "edition_disc"), (True, "waiting")])
def test_the_resolver_adds_each_decided_albums_sets_and_clears_the_others(rate_limited, outcome):
    from music_app.services.musicbrainz_release_identity import _add_leftovers

    albums = [_album(), {**_album(), "id": 2}]
    result = {"classification": "complete", "releases": {RELEASE: MATCHED}, "albums": [
        {"local_album_id": 1, "state": "release", "release_mbid": RELEASE},
        {"local_album_id": 2, "state": "unresolved", "release_mbid": None}]}

    _add_leftovers({"artist_mbid": ARTIST}, albums, result, Client(rate_limited=rate_limited))

    assert [entry["outcome"] for entry in result["albums"][0]["leftovers"]] == [outcome]
    assert result["albums"][1]["leftovers"] == []
    # The edition is stored with its media, so its disc shows its medium title.
    assert (EDITION in result["releases"]) is (outcome == "edition_disc")
    if outcome == "edition_disc":
        assert [medium["position"] for medium in result["releases"][EDITION]["media"]] == [1, 2]


def test_a_second_copy_of_a_paired_song_is_never_a_leftover():
    from music_app.services.musicbrainz_release_identity import _add_leftovers

    album = _album(extra=[])
    album["tracks"] += [{**track, "id": 100 + track["id"], "folder": "Cedar/Copy"} for track in album["tracks"]]
    result = {"classification": "complete", "releases": {RELEASE: MATCHED},
              "albums": [{"local_album_id": 1, "state": "release", "release_mbid": RELEASE}]}
    _add_leftovers({"artist_mbid": ARTIST}, [album], result, Client(rate_limited=False))
    assert result["albums"][0]["leftovers"] == []
