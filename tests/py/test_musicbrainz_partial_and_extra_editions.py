"""An album with more or fewer tracks than every edition of its release group.

More local tracks: the edition is decided when its tracks all pair in order and the extra files
are recognizably extra material (after its last track, a second file at a track's place, or a
bonus, live, demo, remaster or other version name). Fewer: from three files, each the same song
as an edition track in order, the edition is decided and the album marked a partial copy.
Hand-built groups; nothing calls MusicBrainz.
"""
from __future__ import annotations

from music_app.services.musicbrainz_enrichment import _fetch_tracks
from music_app.services.musicbrainz_release_identity import _decision
from tests.py.test_musicbrainz_every_edition import (
    CLOSEST,
    FITTING,
    GROUP,
    SECONDS,
    TITLES,
    _evidence,
    _local,
    _Mirror,
    _signals,
    _tracks,
)

ALBUM = {"id": 7, "title": "Vela", "year": 1972}


def _decided(signals, release_id=FITTING):
    return _decision(ALBUM, {"title": "exact", "group": {"id": GROUP}, "signals": signals, "level": "strong",
                             "release_id": release_id, "disc": None})


def test_extras_after_the_editions_last_track_are_bonus_material_and_decide_the_edition():
    local = _local(TITLES + ["Night Ferry", "Last Lantern"], SECONDS + [201, 233])
    signals = _signals(local, TITLES)
    assert {"superset", "bonus_extras"} <= signals
    decided = _decided(signals)
    assert (decided["state"], decided["release_mbid"]) == ("release", FITTING)


def test_a_second_file_at_a_tracks_place_or_a_version_name_is_bonus_material():
    second_copy = _local(TITLES[:3] + ["Harbour Glow"] + TITLES[3:], SECONDS[:3] + [150] + SECONDS[3:])
    second_copy["tracks"][3]["track_number"] = 3
    for number, track in enumerate(second_copy["tracks"][4:], start=4):
        track["track_number"] = number
    assert "bonus_extras" in _signals(second_copy, TITLES)
    live = _local(TITLES[:3] + ["Cedar Hall (Live)"] + TITLES[3:], SECONDS[:3] + [330] + SECONDS[3:])
    assert "bonus_extras" in _signals(live, TITLES)


def test_unexplained_songs_among_the_editions_own_stay_at_group_level():
    local = _local(TITLES[:3] + ["Bonus Alpha"] + TITLES[3:] + ["Bonus Beta"], SECONDS[:3] + [150] + SECONDS[3:] + [160])
    local["tracks"][3]["title"] = "Night Ferry"
    signals = _signals(local, TITLES)
    assert "superset" in signals and "bonus_extras" not in signals
    assert _decided(signals)["state"] == "release_group"


def test_three_files_of_a_longer_edition_in_order_decide_it_as_a_partial_copy():
    titles = [*TITLES, "Night Ferry", "Last Lantern", "Cedar Coda", "Amber Reprise"]
    seconds = [*SECONDS, 201, 233, 178, 144]
    local = _local([titles[index] for index in (0, 4, 7)], [seconds[index] for index in (0, 4, 7)])
    signals = _signals(local, titles, seconds)
    assert {"incomplete", "partial_copy"} <= signals
    assert _decided(signals)["state"] == "release"
    # Two files never decide; nor do three out of the edition's order.
    assert "incomplete" not in _signals(_local([titles[0], titles[4]], [seconds[0], seconds[4]]), titles, seconds)
    shuffled = _local([titles[index] for index in (4, 0, 7)], [seconds[index] for index in (4, 0, 7)])
    assert "incomplete" not in _signals(shuffled, titles, seconds)
    # Most of an edition is an incomplete copy, not a partial one.
    most = _local(titles[:8], seconds[:8])
    assert "incomplete" in _signals(most, titles, seconds) and "partial_copy" not in _signals(most, titles, seconds)


def test_every_edition_takes_the_one_holding_most_of_the_files_with_bonus_extras_after_it():
    english = [f"English {index}" for index in range(8)]
    closest = {"classification": "complete", "release_id": CLOSEST, "other_releases": True,
               "tracks": [{"title": track["title"], "length": track["length"]} for track in _tracks(english, SECONDS * 2)]}
    shorter = "6b0e2f4c-1d3a-4c5e-8f70-0000000000b4"
    editions = [{"id": CLOSEST, "media": [{"position": 1, "tracks": _tracks(english, SECONDS * 2)}]},
                {"id": shorter, "media": [{"position": 1, "tracks": _tracks(TITLES[:4])}]},
                {"id": FITTING, "media": [{"position": 1, "tracks": _tracks(TITLES)}]}]
    evidence = _evidence()
    local = _local(TITLES + ["Night Ferry", "Last Lantern"], SECONDS + [201, 233])
    assert _fetch_tracks(evidence, local, _Mirror(closest, editions)) is True
    assert evidence["release_id"] == FITTING and "bonus_extras" in evidence["signals"]


# Every same-titled release group of the artist ------------------------------------------------

VELA = "0383dadf-2a4e-4d10-a46a-e9e041da8eb4"
SONGS = [(f"Scene {number}", 180 + number) for number in range(1, 9)]


def _vela_groups(groups, title="Vela", local=SONGS):
    """Resolve the 1996 album "Vela" against an artist whose release groups are ``groups``:
    (id, title, first-release year, edition songs), browsed in pages of 100. Returns the decided
    album and the browsed offsets."""
    from urllib.parse import parse_qs, urlparse

    from music_app.services.musicbrainz_client import MusicBrainzClient
    from music_app.services.musicbrainz_release_identity import resolve_album_releases
    from tests.py.musicbrainz_test_mirror import OK

    by_id = {group: (title, year, songs) for group, title, year, songs in groups}
    credit = [{"name": "Vela", "joinphrase": "", "artist": {"id": VELA, "name": "Vela"}}]
    browsed = []

    def tracks(group):
        return [{"position": number, "title": title, "length": seconds * 1000}
                for number, (title, seconds) in enumerate(by_id[group][2], start=1)]

    def get_json(url, _agent, **_kwargs):
        parsed, query = urlparse(url), parse_qs(urlparse(url).query)
        if parsed.path.endswith("/release-group") and "artist" in query:
            offset = int(query["offset"][0])
            browsed.append(offset)
            return {"release-group-count": len(groups), "release-groups": [
                {"id": group, "title": title, "first-release-date": str(year)}
                for group, title, year, _songs in groups[offset:offset + 100]]}, OK
        if parsed.path.endswith("/release") and "artist" in query:
            return {"release-count": 0, "releases": []}, OK
        if parsed.path.endswith("/release") and "release-group" in query:
            group = query["release-group"][0]
            return {"release-count": 1, "releases": [{"id": group, "date": str(by_id[group][1]), "status": "Official",
                                                      "artist-credit": credit, "media": [
                                                          {"position": 1, "format": "CD",
                                                           "track-count": len(tracks(group)), "tracks": tracks(group)}]}]}, OK
        if parsed.path.endswith("/release-group/"):
            return {"release-groups": []}, OK
        if "/release-group/" in parsed.path:
            group = parsed.path.rsplit("/", 1)[-1]
            return {"id": group, "title": by_id[group][0], "primary-type": "Album", "secondary-types": ["Soundtrack"],
                    "first-release-date": str(by_id[group][1])}, OK
        if "/release/" in parsed.path and "query" not in query:
            group = parsed.path.rsplit("/", 1)[-1]
            return {"id": group, "title": by_id[group][0], "date": str(by_id[group][1]),
                    "release-group": {"id": group}, "artist-credit": credit,
                    "media": [{"position": 1, "track-count": len(tracks(group)), "tracks": tracks(group)}]}, OK
        if parsed.path.endswith("/release/") or parsed.path.endswith("/recording/"):
            return {"count": 0, "releases": [], "recordings": []}, OK
        if parsed.path.endswith("/release-group/"):
            return {"release-groups": []}, OK
        raise AssertionError(f"unexpected request {url}")

    album = {"id": 9, "title": title, "year": 1996,
             "tracks": [{"title": title, "duration_seconds": seconds, "disc_number": 1, "track_number": number}
                        for number, (title, seconds) in enumerate(local, start=1)]}
    outcome = resolve_album_releases({"artist_mbid": VELA, "canonical_name": "Vela", "local_name": "Vela",
                                      "albums": [album]},
                                     client=MusicBrainzClient(base_url="http://127.0.0.1:5050/ws/2",
                                                              user_agent="Test", get_json=get_json))
    [decided] = outcome["albums"]
    return decided, browsed


def _group(number):
    return f"0383dadf-2a4e-4d10-a46a-{number:012d}"


STAGE = (_group(1), "Vela", 1976, [(title, seconds + 40) for title, seconds in SONGS[:5]] + [("Overture", 120)])
FILM = (_group(2), "Vela: The Motion Picture", 1996, SONGS)
FILLERS = [(_group(100 + number), f"Filler {number}", 2001, [("Other", 99)]) for number in range(130)]


def test_a_longer_titled_group_past_the_first_page_is_compared_when_the_same_titled_one_fits_no_edition():
    """An artist with many release groups: the group titled like the album is on the first page, its
    soundtrack ("Vela: The Motion Picture") on the second. The release pass browses every page and
    finds the soundtrack's edition holding every file."""
    decided, browsed = _vela_groups([STAGE, *FILLERS, FILM])
    assert browsed[:2] == [0, 100]
    assert (decided["state"], decided["release_group_mbid"], decided["release_mbid"]) == ("release", FILM[0], FILM[0])


def test_past_two_other_same_titled_groups_and_a_fitting_one_of_another_year_the_albums_year_decides():
    """Every same-titled group is compared, not two: three cast recordings first (one a later revival
    whose edition also holds every song), then the film soundtrack of the album's own year."""
    casts = [(_group(3 + number), "Vela", 1976 + number, STAGE[3]) for number in range(3)]
    revival = (_group(9), "Vela", 2025, SONGS)
    decided, _browsed = _vela_groups([STAGE, *casts, revival, *FILLERS, FILM])
    assert (decided["state"], decided["release_group_mbid"]) == ("release", FILM[0])
    # The negative: with no group of the album's year, the revival holding every song decides.
    decided, _browsed = _vela_groups([STAGE, *casts, revival, *FILLERS])
    assert (decided["state"], decided["release_group_mbid"]) == ("release", revival[0])


def test_a_budget_spent_before_the_albums_year_is_reached_decides_no_group_of_another_year():
    """Many cast recordings, then a revival holding every song, then the film of the album's year: when
    the job's requests run out among the casts, the revival is not taken for want of the film."""
    casts = [(_group(20 + number), "Vela", 1976 + number, STAGE[3]) for number in range(40)]
    revival = (_group(9), "Vela", 2025, SONGS)
    decided, _browsed = _vela_groups([STAGE, revival, *casts, FILM])
    # The group decided keeps its closest edition, marked as no matching edition (matcher 12).
    assert decided["release_group_mbid"] != revival[0]
    assert decided["release_mbid"] == decided["release_group_mbid"] and decided["edition"]["no_matching_edition"]


def test_a_group_joining_the_albums_title_with_others_never_decides_on_an_edition_of_another_count():
    """"Cold Harbour / Night Lights" (two albums in one) holds every file in order among its other songs,
    and "Cold Harbour / Lantern Road" every file but the last two: the files are one of its albums, which
    shows nothing about which release is the album's own. The group titled as the album stays, with its
    closest edition marked as no matching edition (matcher 12)."""
    own = (_group(4), "Cold Harbour", 1976, STAGE[3])
    lights = (_group(5), "Cold Harbour / Night Lights", 1990,
              SONGS + [("Light One", 200), ("Light Two", 210), ("Light Three", 220)])
    road = (_group(6), "Cold Harbour / Lantern Road", 1990, SONGS[:6])
    for joined in (lights, road):
        decided, _browsed = _vela_groups([own, joined], title="Cold Harbour")
        assert (decided["release_group_mbid"], decided["release_mbid"]) == (own[0], own[0]), joined[1]
        assert "closest_edition" in decided["signals"] and decided["edition"]["no_matching_edition"]


# The less than certain marker ---------------------------------------------------------------------

def test_a_decision_short_of_certain_evidence_carries_its_tier_and_evidence_classes():
    from music_app.services.musicbrainz_release_identity import certainty_marker

    certain = {"track_list", "track_count", "durations", "year"}
    assert certainty_marker("release", certain) == (None, None)
    assert certainty_marker("release", {"track_list", "durations", "incomplete", "partial_copy"}) == (
        "cautious", ["incomplete", "partial_copy"])
    # Matcher 16: bonus files beside an edition's own tracks, and another credit on a whole agreeing track list,
    # fall short no more (test_musicbrainz_certain_matches_v16.py holds both sides of each).
    assert certainty_marker("release", {"track_list", "superset", "bonus_extras"}) == (None, None)
    assert certainty_marker("release", {"track_list", "superset", "bonus_extras", "renamed_track"}) == (
        "cautious", ["bonus_extras", "renamed_track"])
    assert certainty_marker("release", certain | {"artist_differs"}) == (None, None)
    assert certainty_marker("release", {"track_list", "track_count", "artist_differs"}) == (
        "owner_check", ["artist_differs"])
    assert certainty_marker("unresolved", {"partial_copy", "incomplete"}) == (None, None), "nothing decided, no marker"


def test_an_edition_holding_every_file_among_more_tracks_is_the_albums_own_with_its_gaps():
    """Every file pairs with the one edition of the group titled as the album, which simply has more
    tracks (two between the files and two after them): that edition is the album's own, with its
    gaps stored as missing tracks, not the closest of none."""
    longer = SONGS[:3] + [("Lost Song", 205), ("Second Lost Song", 215)] + SONGS[3:] + [("Coda", 90), ("Reprise", 95)]
    own = (_group(7), "Vela", 1996, longer)
    decided, _browsed = _vela_groups([own])
    assert (decided["state"], decided["release_mbid"]) == ("release", own[0])
    assert not decided["edition"]["no_matching_edition"] and "closest_edition" not in decided["signals"]
    assert [entry["release_position"] for entry in decided["edition"]["unpaired_release_positions"]] == [
        4, 5, len(longer) - 1, len(longer)]


def test_two_files_every_one_paired_with_a_longer_edition_take_it_as_the_albums_own_with_its_gaps():
    """Two files are too few for a partial copy; the group's closest edition holds both, and nothing
    else is local: it is the album's own edition, its other tracks stored as gaps."""
    own = (_group(8), "Vela", 1996, SONGS)
    decided, _browsed = _vela_groups([own], local=SONGS[2:4])
    assert (decided["state"], decided["release_mbid"]) == ("release", own[0])
    assert not decided["edition"]["no_matching_edition"] and "closest_edition" not in decided["signals"]
    assert [entry["release_position"] for entry in decided["edition"]["unpaired_release_positions"]] == [
        1, 2, 5, 6, 7, 8]
    # A file the edition lacks keeps it the closest of none.
    decided, _browsed = _vela_groups([own], local=SONGS[2:4] + [("Unrelated Song", 400)])
    assert decided["edition"]["no_matching_edition"] and "closest_edition" in decided["signals"]


def test_files_after_an_editions_own_in_order_leave_it_the_albums_own_with_its_gaps():
    """Four files pair in order with a longer edition and two more follow them: the edition is the
    album's own, its other tracks gaps, the two files left over for LOCAL EXTRAS. A file among the
    edition's own, or fewer than three paired, keeps it the closest of none."""
    own = (_group(8), "Vela", 1996, SONGS)
    extras = [("Unrelated Song", 400), ("Another Unrelated Song", 410)]
    decided, _browsed = _vela_groups([own], local=SONGS[1:5] + extras)
    assert (decided["state"], decided["release_mbid"]) == ("release", own[0])
    assert not decided["edition"]["no_matching_edition"] and "closest_edition" not in decided["signals"]
    assert [entry["release_position"] for entry in decided["edition"]["unpaired_release_positions"]] == [1, 6, 7, 8]
    decided, _browsed = _vela_groups([own], local=SONGS[1:3] + extras[:1] + SONGS[3:5])
    assert decided["edition"]["no_matching_edition"]
    decided, _browsed = _vela_groups([own], local=SONGS[1:3] + extras)
    assert decided["state"] != "release" or decided["edition"]["no_matching_edition"]


def test_extras_after_an_edition_whose_lengths_are_off_keep_it_the_closest_of_none():
    from music_app.services.musicbrainz_release_identity import extras_trail
    release = {"media": [{"position": 1, "tracks": [{"position": n, "length": 200_000} for n in range(1, 6)]}]}
    paired = {"unpaired": [4, 5], "aligned": True,
              "pairing": [{"release_disc": 1, "release_position": n, "length_delta_s": delta}
                          for n, delta in enumerate((0.5, -1.0, 2.0, 40.0), start=1)]}
    assert not extras_trail(paired, 6, release)
    # Within 3 % of a 200 s track (6 s) it fits, as a title pair does.
    fitting = paired["pairing"][:3] + [{**paired["pairing"][3], "length_delta_s": 5.5}]
    assert extras_trail({**paired, "pairing": fitting}, 6, release)
