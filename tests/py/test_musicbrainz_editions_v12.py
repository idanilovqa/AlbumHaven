"""Which edition, disc or release an album is (matcher 12): tolerances, separate releases before box sets and
joined releases, a disc of a larger release, editions whose extra disc matches. Hand-built tracklists; nothing
calls MusicBrainz.
"""
from __future__ import annotations

from music_app.services.musicbrainz_enrichment import _fetch_tracks, _match_release_titles
from music_app.services.musicbrainz_evidence import album_level, album_signals
from music_app.services.musicbrainz_release_identity import _best_hit, _release_by_title_and_artist
from music_app.services.musicbrainz_track_order import pair_tracks

TITLES = ["First Glow", "Quiet Away", "The Glass Plateau", "Above Harbour", "An Arc Of Swallows", "Not Yet Named",
          "The Cold Air", "Among Fields Of Salt", "Wind In Low Fences", "Fading Glow"]
SECONDS = [427, 89, 254, 174, 385, 230, 133, 204, 237, 254]


def _local(titles=TITLES, seconds=SECONDS, title="Glass Plateau"):
    return {"title": title, "year": 1980, "tracks": [
        {"title": name, "duration_seconds": length, "disc_number": 1, "track_number": number}
        for number, (name, length) in enumerate(zip(titles, seconds), start=1)]}


def _remote(titles=TITLES, seconds=SECONDS):
    return [{"position": number, "title": name, "length": length * 1000}
            for number, (name, length) in enumerate(zip(titles, seconds), start=1)]


def test_the_same_title_at_the_same_place_4_seconds_apart_is_that_track():
    """A title pair holds within 3 s or 3% of the track's length: 4 s of 389 s."""
    remote = _remote(seconds=[428, 89, 254, 176, 389, 231, 134, 205, 238, 254])
    paired = pair_tracks(_local()["tracks"], {"media": [{"position": 1, "format": "CD", "tracks": remote}]})
    assert (paired["quality"], paired["unpaired"], paired["missing"]) == ("order_exact", [], [])
    assert {"durations", "track_list", "track_count"} <= album_signals(_local(), {"first_release_date": "1980",
                                                                                  "tracks": remote})


class _Lookups:
    def __init__(self, releases):
        self.releases = releases

    def call(self, method, release_id, **_kwargs):
        assert method == "lookup_release_tracklist", method
        return {"classification": "complete", "release": self.releases[release_id]}


def test_an_album_that_is_one_disc_of_a_two_disc_release_decides_as_that_disc():
    act_one = [f"Act One Scene {number}" for number in range(1, 11)]
    act_two = ["Sugar Hill Castle", "The Prince Arrives", "Divertimento", "Waltz Of The Petals", "Duet", "Apotheosis"]
    act_two_seconds = [293, 270, 708, 415, 526, 314]
    release = {"id": "rel-ballet", "release_group_id": "grp-ballet", "title": "Winter Ballet", "media": [
        {"position": 1, "format": "CD", "tracks": _remote(act_one, [200] * 10)},
        {"position": 2, "format": "CD", "tracks": _remote(act_two, act_two_seconds)}]}
    album = _local(act_two, act_two_seconds, title="Winter Ballet (CD2)")
    hit = {"id": "rel-ballet", "release_group_id": "grp-ballet", "track_count": 16, "date": "1980"}
    evidence, full, settled = _best_hit(album, [(hit, "exact")], _Lookups({"rel-ballet": release}), {})
    assert (evidence["release_id"], evidence["disc"], settled) == ("rel-ballet", 2, True)
    assert {"track_count", "track_list", "durations"} <= evidence["signals"]
    assert "incomplete" not in evidence["signals"]


def _ballet():
    act_one = [f"Act One Scene {number}" for number in range(1, 11)]
    act_two = ["Sugar Hill Castle", "The Prince Arrives", "Divertimento", "Waltz Of The Petals", "Duet", "Apotheosis"]
    act_two_seconds = [293, 270, 708, 415, 526, 314]
    media = [{"position": 1, "format": "CD", "tracks": _remote(act_one, [200] * 10)},
             {"position": 2, "format": "CD", "tracks": _remote(act_two, act_two_seconds)}]
    return media, _local(act_two, act_two_seconds, title="Winter Ballet (CD2)")


class _BalletGroup:
    remaining = 100

    def __init__(self, media):
        self.media = media

    def call(self, method, group_id, **kwargs):
        if method == "release_group_editions":
            return {"classification": "complete", "releases": [{"id": "rel-ballet", "media": self.media}]}
        assert method == "release_group_tracks", method
        if kwargs.get("exclude"):
            return {"classification": "not_found", "tracks": []}
        return {"classification": "complete", "release_id": "rel-ballet", "other_releases": False,
                "tracks": [{"title": track["title"], "length": track["length"]}
                           for medium in self.media for track in medium["tracks"]]}


def test_an_album_pairing_as_an_incomplete_copy_is_compared_with_each_disc_too():
    media, album = _ballet()
    evidence = {"title": "exact", "group": {"id": "grp-ballet", "title": "Winter Ballet"},
                "remote": {"first_release_date": "1980"}, "signals": set(), "level": album_level("exact", set()),
                "release_id": None, "disc": None}
    assert _fetch_tracks(evidence, album, _BalletGroup(media)) is True
    assert (evidence["release_id"], evidence["disc"]) == ("rel-ballet", 2)
    assert "incomplete" not in evidence["signals"]


class _BalletSearch(_BalletGroup):
    """The release-group index finds the group; the budget is nearly spent, so no edition listing is asked."""
    remaining = 20

    def call(self, method, *args, **kwargs):
        if method == "search_release_groups":
            return {"classification": "complete", "release_groups": [
                {"id": "grp-ballet", "title": "Winter Ballet", "first_release_date": "1980",
                 "credits": [{"name": "Harbour Radio Orchestra"}]}]}
        if method == "lookup_release_tracklist":
            return {"classification": "complete", "release": {"id": "rel-ballet", "release_group_id": "grp-ballet",
                                                              "title": "Winter Ballet", "media": self.media}}
        assert method != "release_group_editions", "no edition listing on a spent budget"
        return super().call(method, *args, **kwargs)


def test_the_looked_up_release_decides_which_disc_an_album_is_without_another_request():
    media, album = _ballet()
    result, release = _release_by_title_and_artist(album, "Harbour Radio Orchestra", _BalletSearch(media), {})
    assert (result["state"], result["disc_position"], release["id"]) == ("release", 2, "rel-ballet")
    assert "incomplete" not in result["signals"]


def test_of_the_releases_titled_like_the_album_the_one_whose_tracks_agree_replaces_a_partial_title():
    """A self-titled debut filed in a group named after its hit single: only its releases carry the album's
    title. The first such release lists no discs; the next has the album's count and year."""
    album = _local(title="Harbour Lights")
    album["year"] = "1967"
    held = {"title": "partial", "group": {"id": "grp-best-of", "title": "The Best of Harbour Lights"},
            "remote": {"first_release_date": "1990"}, "signals": {"track_list"},
            "level": album_level("partial", {"track_list"}), "release_id": "rel-best-of", "disc": None}

    def release(release_id, discs):
        return {"id": release_id, "title": "Harbour Lights", "release_group_id": "grp-single-titled",
                "release_group_title": "Pale Sails", "date": "1967-09-01", "discs": discs}

    candidate = {"mbid": "artist", "albums": [held], "release_browse": [
        release("rel-no-discs", []), release("rel-uk-lp", [{"position": 1, "track_count": 10, "format": "12\" Vinyl"}])]}
    _match_release_titles(candidate, [album], ("Harbour Lights",), mirror=None)
    chosen = candidate["albums"][0]
    assert (chosen["release_id"], chosen["title"]) == ("rel-uk-lp", "exact")
    assert {"track_count", "year"} <= chosen["signals"]



class _Editions:
    remaining = 100

    def __init__(self, releases):
        self.releases = releases

    def call(self, method, *args, **kwargs):
        assert method == "release_group_editions", method
        return {"classification": "complete", "releases": self.releases}


def test_a_two_disc_album_prefers_the_edition_whose_second_disc_is_its_own():
    """The album's discs: the original six songs, then six sessions songs. One edition is the six songs alone (the
    sessions disc left over as extras); the other adds nine studio sequences to disc 1 (21 tracks, farther from the
    album's 12 than the 6) and has the sessions as its disc 2."""
    from music_app.services.musicbrainz_enrichment import _every_edition
    album_songs = ["Then What", "Free Loader", "Green Into Blue", "Every Blue", "Flame Sketch", "Flame Sketch (Take 2)"]
    album_seconds = [562, 586, 337, 692, 566, 571]
    session_songs = ["Dolphin Street", "Frances Dance", "Stella Lane", "Love Unsold", "Frances Dance (Take 2)",
                     "Then What (Live)"]
    session_seconds = [589, 349, 284, 707, 351, 1049]
    album = {"title": "Shade Of Blue", "year": "1959", "tracks": [
        {"title": title, "duration_seconds": seconds, "disc_number": disc, "track_number": number}
        for disc, titles, lengths in ((1, album_songs, album_seconds), (2, session_songs, session_seconds))
        for number, (title, seconds) in enumerate(zip(titles, lengths), start=1)]}
    single = {"id": "rel-single", "date": "1997", "media": [
        {"position": 1, "format": "CD", "tracks": _remote(album_songs, album_seconds)}]}
    legacy = {"id": "rel-legacy", "date": "2008", "media": [
        {"position": 1, "format": "CD", "tracks": _remote(album_songs + [f"Sequence {n}" for n in range(1, 10)],
                                                          album_seconds + [53, 87, 90, 115, 13, 118, 45, 72, 18])},
        {"position": 2, "format": "CD", "tracks": _remote(session_songs, session_seconds)}]}
    best = {"title": "exact", "group": {"id": "grp-blue", "title": "Shade Of Blue", "first_release_date": "1959"},
            "remote": {"first_release_date": "1959"}, "signals": set(), "level": None, "release_id": None, "disc": None}
    found = _every_edition(album, best, _Editions([single, legacy]))
    assert (found["release_id"], found["disc"]) == ("rel-legacy", None)


def _with_fillers():
    """The release interleaves a 6-second track titled only by its own number after each song."""
    tracks = []
    for title, seconds in zip(TITLES, SECONDS):
        tracks.append({"title": title, "length": seconds * 1000})
        tracks.append({"title": str(len(tracks) + 1), "length": 6000})
    return [{**track, "position": number} for number, track in enumerate(tracks, start=1)]


def test_tracks_titled_only_by_their_own_number_and_a_few_seconds_long_are_no_songs():
    remote = _with_fillers()
    assert {"track_count", "track_list", "durations"} <= album_signals(_local(), {"first_release_date": "1980",
                                                                                   "tracks": remote})
    paired = pair_tracks(_local()["tracks"], {"media": [{"position": 1, "format": "CD", "tracks": remote}]})
    assert (paired["quality"], paired["unpaired"], paired["missing"]) == ("order_exact", [], [])
    assert [pair["release_position"] for pair in paired["pairing"]] == list(range(1, 20, 2))


def test_a_short_track_with_a_real_title_or_another_number_is_a_song():
    for last in ("Coda", "7"):
        remote = _remote(TITLES + [last], SECONDS + [6])
        paired = pair_tracks(_local()["tracks"], {"media": [{"position": 1, "format": "CD", "tracks": remote}]})
        assert paired["missing"] == [{"release_disc": 1, "release_position": 11}]
