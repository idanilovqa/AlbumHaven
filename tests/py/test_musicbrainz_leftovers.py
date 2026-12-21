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
    def __init__(self, releases, *, on=(EDITION,), budget=100, failing=False, editions=()):
        self.releases, self.on, self.remaining, self.failing, self.calls = releases, on, budget, failing, []
        self.editions = list(editions)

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
        if method == "release_group_editions":
            return {"classification": "complete", "releases": self.editions}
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


def _ambiguous_album():
    album = _album(extra=[])
    # Two songs fitting no release track's length or title: unclear, never another edition's.
    album["tracks"][1].update(title="Unknown 2", duration_seconds=400)
    album["tracks"].append({"id": 21, "title": "Unknown 3", "duration_seconds": 401, "disc_number": 1,
                            "track_number": 3, "folder": "Cedar"})
    return album, {**MATCHED, "media": [_medium(1, [("Opening", 200), ("Closing", 301), ("Encore", 300)])]}


def test_an_ambiguous_pairing_still_searches_and_waits_only_when_nothing_holds_the_set():
    album, matched = _ambiguous_album()
    mirror = Mirror({})
    entries = album_leftovers(album, matched, [ARTIST], mirror, observed_at=NOW)
    # Which songs the release lacks is not certain, so a set found nowhere is no "extra" yet.
    assert [(entry["outcome"], entry["diagnostic"], entry["track_ids"]) for entry in entries] == [
        ("waiting", "pairing_ambiguous", [2, 21])]
    assert "search_recordings" in mirror.calls


def test_an_ambiguous_pairing_no_longer_blocks_finding_the_sets_own_release():
    album, matched = _ambiguous_album()
    ep = {"id": EP, "release_group_id": "00000000-0000-4000-8000-0000000000b9",
          "media": [_medium(1, [("Unknown 2", 400), ("Unknown 3", 401)])]}
    entries = album_leftovers(album, matched, [ARTIST], Mirror({EP: ep}, on=(EP,)), observed_at=NOW)
    assert [(entry["outcome"], entry["release_mbid"]) for entry in entries] == [("own_release", EP)]


def test_copies_of_a_paired_song_are_never_leftovers_and_copies_of_an_extra_follow_it():
    album = _album()
    copy_of_paired = {**album["tracks"][0], "id": 31, "folder": "Cedar/Copy"}
    copy_of_extra = {**album["tracks"][2], "id": 32, "folder": "Cedar/Copy"}
    folded = {**album, "copies": [(copy_of_paired, album["tracks"][0]), (copy_of_extra, album["tracks"][2])]}
    assert _sets(Mirror({}), folded) == [("Cedar/Bonus", "none", None, None, [11, 12]),
                                         ("Cedar/Copy", "none", None, None, [32])]


def test_a_file_holding_the_whole_release_is_set_aside():
    songs = [("Opening", 700), ("Closing", 800)]
    album = _album(extra=[("Cedar (full album)", 1505)])
    for track, (title, seconds) in zip(album["tracks"], songs):
        track.update(title=title, duration_seconds=seconds)
    mirror = Mirror({})
    assert album_leftovers(album, {**MATCHED, "media": [_medium(1, songs)]}, [ARTIST], mirror, observed_at=NOW) == []
    assert mirror.calls == []


def test_candidates_are_tried_by_fit_not_by_mbid_past_the_cap():
    from music_app.services.musicbrainz_leftovers import MAX_CANDIDATES

    ep = "00000000-0000-4000-8000-00000000ffff"  # sorts after every compilation
    compilations = [f"00000000-0000-4000-8000-0000000001{n:02d}" for n in range(MAX_CANDIDATES + 2)]
    releases = {ep: {"id": ep, "release_group_id": "g", "media": [_medium(1, EXTRA)]}}

    class Ranked(Mirror):
        def call(self, method, *args, **kwargs):
            if method == "search_recordings":
                self.calls.append(method)
                # The search ranks the EP's own recording first; compilations hold a loose title match.
                return {"classification": "complete", "recordings": [
                    {"id": "r1", "title": args[0], "release_mbids": [ep]},
                    {"id": "r2", "title": f"{args[0]} (remastered)", "release_mbids": compilations}]}
            return super().call(method, *args, **kwargs)

    mirror = Ranked(releases)
    assert _sets(mirror) == [("Cedar/Bonus", "own_release", ep, None, [11, 12])]
    assert mirror.calls.count("lookup_release_tracklist") == 1


def test_past_the_candidate_cap_the_set_waits_and_says_why():
    from music_app.services.musicbrainz_leftovers import MAX_CANDIDATES

    compilations = tuple(f"00000000-0000-4000-8000-0000000001{n:02d}" for n in range(MAX_CANDIDATES + 1))
    entries = album_leftovers(_album(), MATCHED, [ARTIST], Mirror({}, on=compilations), observed_at=NOW)
    assert [(entry["outcome"], entry["diagnostic"]) for entry in entries] == [("waiting", "candidate_cap")]


def test_an_album_that_pairs_every_song_has_no_leftovers_whatever_its_titles_say(monkeypatch):
    """The title-form rule is the pairing's (stub here): once it pairs every song, nothing is left."""
    from music_app.services import musicbrainz_leftovers

    monkeypatch.setattr(musicbrainz_leftovers, "pair_tracks",
                        lambda tracks, release: {"quality": "exact", "unpaired": []})
    album = _album(extra=[("Overture (Part 1)", 105)])
    mirror = Mirror({})
    assert album_leftovers(album, MATCHED, [ARTIST], mirror, observed_at=NOW) == []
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
    # A second copy of each paired song (R1): the resolver folds them, so they are never leftovers.
    albums[0]["tracks"] += [{**track, "id": 50 + track["id"], "folder": "Cedar/Copy"}
                            for track in albums[0]["tracks"][:2]]
    result = {"classification": "complete", "releases": {RELEASE: MATCHED}, "albums": [
        {"local_album_id": 1, "state": "release", "release_mbid": RELEASE},
        {"local_album_id": 2, "state": "unresolved", "release_mbid": None}]}

    _add_leftovers({"artist_mbid": ARTIST}, albums, result, Client(rate_limited=rate_limited))

    assert [(entry["outcome"], entry["track_ids"]) for entry in result["albums"][0]["leftovers"]] == [
        (outcome, [11, 12])]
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


def test_a_file_left_at_the_slot_of_a_release_track_is_that_track_unconfirmed_never_an_extra():
    album = _album(extra=[])
    album["tracks"].insert(1, {"id": 3, "title": "Track 2", "duration_seconds": 400, "disc_number": 1,
                               "track_number": 2, "folder": "Cedar"})
    album["tracks"][2]["track_number"] = 3
    matched = {**MATCHED, "media": [_medium(1, [("Opening", 200), ("Middle", 250), ("Closing", 300)])]}
    mirror = Mirror({})
    assert album_leftovers(album, matched, [ARTIST], mirror, observed_at=NOW) == []
    assert mirror.calls == []
    # The negative: a file past the release's end is no slot's, and is searched as an extra.
    album["tracks"].append({"id": 4, "title": "Bonus", "duration_seconds": 100, "disc_number": 1,
                            "track_number": 4, "folder": "Cedar"})
    assert [entry["track_ids"] for entry in album_leftovers(album, matched, [ARTIST], Mirror({}), observed_at=NOW)] == [[4]]


LATER = "00000000-0000-4000-8000-0000000000c4"


def _edition(mbid, date, bonus, disambiguation=None):
    return {"id": mbid, "release_group_id": GROUP, "date": date, "disambiguation": disambiguation,
            "media": [_medium(1, [*MAIN, ("Night Ferry", 200), *bonus])]}


def test_songs_among_another_editions_tracks_are_a_bonus_from_that_edition_lengths_first_then_earliest():
    # Neither a disc nor a release of their own: the album's group has an edition holding them among other tracks.
    fitting = _edition(EDITION, "2008-09-30", [("Bonus One (outtake)", 181), ("Bonus Two", 190)], "anniversary")
    off = _edition(LATER, "2001", [("Bonus One", 240), ("Bonus Two", 190)])
    later = {**fitting, "id": EP, "date": "2010"}
    mirror = Mirror({EDITION: fitting}, on=(), editions=[off, later, fitting])
    entry = album_leftovers(_album(), MATCHED, [ARTIST], mirror, observed_at=NOW)[0]
    assert (entry["outcome"], entry["release_mbid"], entry["release_group_mbid"], entry["track_ids"]) == (
        "other_edition", EDITION, GROUP, [11, 12])
    assert entry["edition_tracks"] == [
        {"track_id": 11, "release_disc": 1, "release_position": 4, "title": "Bonus One (outtake)"},
        {"track_id": 12, "release_disc": 1, "release_position": 5, "title": "Bonus Two"}]
    assert entry["signals"] == ["durations", "track_list"]
    assert mirror.calls.count("release_group_editions") == 1


def test_a_set_another_edition_holds_only_in_part_stays_local_extras():
    partial = _edition(EDITION, "2008", [("Bonus One", 180)])
    assert _sets(Mirror({}, on=(), editions=[partial])) == [("Cedar/Bonus", "none", None, None, [11, 12])]


def test_a_song_the_matched_release_holds_too_is_never_a_bonus_from_another_edition():
    # Left unpaired only by an unsure pairing: every edition holds the release's own songs, so none is a bonus.
    edition = _edition(EDITION, "2008", [("Bonus One", 180), ("Bonus Two", 190)])
    album = _album(extra=[("Closing", 300)])
    entries = album_leftovers(album, MATCHED, [ARTIST], Mirror({}, on=(), editions=[edition]), observed_at=NOW)
    assert [entry["outcome"] for entry in entries] in ([], ["none"], ["waiting"])
