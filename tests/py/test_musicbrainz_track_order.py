"""Track order and matched edition: one test per rule, with negatives.

A track was paired by position with another song of its release. Hand-built in that shape: the same tracks
with two swapped, every duration distinct. Nothing calls MusicBrainz.
"""
from __future__ import annotations

from urllib.parse import parse_qs, urlparse

from music_app.services.musicbrainz_release_identity import _complete
from music_app.services.musicbrainz_track_order import pair_tracks
from tests.py.musicbrainz_test_mirror import OK

GROUP = "7c5e1b8a-0d2f-4a7e-9b1c-000000000001"
CHOSEN = "7c5e1b8a-0d2f-4a7e-9b1c-0000000000a1"
EXACT = "7c5e1b8a-0d2f-4a7e-9b1c-0000000000a2"
OTHER = "7c5e1b8a-0d2f-4a7e-9b1c-0000000000a3"
TITLES = ["The Book of Heavy Metal", "Into the Fire", "Let Me Out", "Crusaders' Anthem", "No Way",
          "The Sledge", "M.O.D.", "Unbreakable Chain", "Tired", "Chasing the Dragon", "The Mirror",
          "Only for the Night"]
SECONDS = [262, 228, 251, 305, 219, 244, 237, 268, 276, 233, 290, 315]


def _local(order=range(12), titles=TITLES):
    return [{"title": titles[index], "duration_seconds": SECONDS[index], "disc_number": 1, "track_number": number}
            for number, index in enumerate(order, start=1)]


def _release(release_id, order=range(12), titles=TITLES, title="The Book of Heavy Metal"):
    return {"id": release_id, "title": title, "release_group_id": GROUP, "artist_credit": [], "media": [{
        "position": 1, "title": None, "track_count": 12,
        "tracks": [{"position": number, "title": titles[index], "length": SECONDS[index] * 1000, "artist_credit": []}
                   for number, index in enumerate(order, start=1)]}]}


# MusicBrainz lists "Only for the Night" before "The Mirror"; the local files the reverse.
SWAPPED = [*range(10), 11, 10]


# Pairing -------------------------------------------------------------------------------

def test_the_same_order_is_order_exact_with_no_pairing_to_store():
    assert pair_tracks(_local(), _release(CHOSEN)) == {"quality": "order_exact", "pairing": [], "aligned": 12,
                                                       "unpaired": []}


def test_dream_evil_the_mirror_pairs_by_content_not_by_position():
    paired = pair_tracks(_local(), _release(CHOSEN, SWAPPED))
    assert paired["quality"] == "reordered"
    assert {(row["track_number"], row["release_position"]) for row in paired["pairing"]} >= {(11, 12), (12, 11)}
    assert all(row["disc_number"] == row["release_disc"] == 1 for row in paired["pairing"])
    assert len(paired["pairing"]) == 12


def test_duration_pairs_a_track_whose_title_differs_when_it_is_unambiguous():
    titles = TITLES[:10] + ["Track 11", "Only for the Night"]
    paired = pair_tracks(_local(titles=titles), _release(CHOSEN, SWAPPED))
    assert paired["quality"] == "reordered"
    assert {"disc_number": 1, "track_number": 11, "release_disc": 1, "release_position": 12} in paired["pairing"]


def test_near_equal_durations_without_a_title_match_are_ambiguous():
    seconds = SECONDS[:10] + [300, 301]
    local = [{**track, "title": f"Unknown {track['track_number']}", "duration_seconds": seconds[index]}
             if index >= 10 else track for index, track in enumerate(_local())]
    release = _release(CHOSEN)
    for index in (10, 11):
        release["media"][0]["tracks"][index]["length"] = seconds[21 - index] * 1000
    assert pair_tracks(local, release) == {"quality": "ambiguous", "pairing": [], "aligned": 10,
                                           "unpaired": [10, 11]}


def test_a_title_mismatch_with_no_duration_within_tolerance_is_ambiguous_too():
    local = _local(titles=TITLES[:10] + ["Unknown", "Only for the Night"])
    local[10]["duration_seconds"] = 100
    assert pair_tracks(local, _release(CHOSEN))["quality"] == "ambiguous"


# Edition choice ------------------------------------------------------------------------

class _Mirror:
    """The resolver's budgeted mirror, replaying hand-built answers."""

    def __init__(self, editions, tracklists, remaining=100):
        self.remaining, self.calls = remaining, []
        self._editions, self._tracklists = editions, tracklists

    def call(self, method, *args, **_kwargs):
        if self.remaining <= 0:
            return None
        self.remaining -= 1
        self.calls.append((method, *args))
        if method == "lookup_release_group":
            return {"classification": "complete", "release_group": {"id": GROUP, "title": "The Book of Heavy Metal"}}
        if method == "release_group_editions":
            return {"classification": "complete", "releases": self._editions}
        if method == "lookup_release_tracklist":
            return {"classification": "complete", "release": self._tracklists[args[0]]}
        raise AssertionError(method)


def _decide(local, chosen, editions, tracklists, *, remaining=100, title="The Book of Heavy Metal"):
    result = {"local_album_id": 1, "local_title": title, "state": "release",
              "release_group_mbid": GROUP, "release_mbid": CHOSEN, "disc_position": None, "signals": [],
              "diagnostic": None}
    mirror = _Mirror(editions, tracklists, remaining)
    outcome = _complete([{"id": 1, "title": title, "tracks": local}], [result], mirror,
                        {CHOSEN: chosen})
    return outcome["albums"][0], mirror.calls, outcome["releases"]


def _edition(release_id, count=12, date="2004", title="The Book of Heavy Metal"):
    return {"id": release_id, "track_count": count, "date": date, "title": title}


# A Japanese edition's title: its own script, then the original after "=".
JAPANESE_TITLE = "ブック・オブ・ヘヴィ・メタル = The Book of Heavy Metal"
SECOND = "7c5e1b8a-0d2f-4a7e-9b1c-0000000000a4"


def test_a_latin_album_moves_from_an_edition_titled_in_another_script_to_a_latin_one_in_the_same_order():
    result, calls, releases = _decide(
        _local(), _release(CHOSEN, title=JAPANESE_TITLE),
        [_edition(CHOSEN, title=JAPANESE_TITLE), _edition(EXACT)], {EXACT: _release(EXACT)})
    assert (result["release_mbid"], result["edition"]["match_quality"]) == (EXACT, "order_exact")
    assert EXACT in releases
    assert [call[0] for call in calls] == ["lookup_release_group", "release_group_editions", "lookup_release_tracklist"]


def test_editions_whose_title_fits_are_compared_first():
    others = ["7c5e1b8a-0d2f-4a7e-9b1c-0000000000b%d" % index for index in range(3)]
    result, calls, _releases = _decide(
        _local(), _release(CHOSEN, title=JAPANESE_TITLE),
        [*(_edition(other, date="1983", title=JAPANESE_TITLE) for other in others), _edition(EXACT, date="1990")],
        {EXACT: _release(EXACT), **{other: _release(other, title=JAPANESE_TITLE) for other in others}})
    assert result["release_mbid"] == EXACT
    assert [call for call in calls if call[0] == "lookup_release_tracklist"] == [("lookup_release_tracklist", EXACT)]


def test_track_order_outranks_the_title_script():
    result, _calls, _releases = _decide(
        _local(), _release(CHOSEN, title=JAPANESE_TITLE), [_edition(CHOSEN, title=JAPANESE_TITLE), _edition(OTHER)],
        {OTHER: _release(OTHER, SWAPPED)})
    assert (result["release_mbid"], result["edition"]["match_quality"]) == (CHOSEN, "order_exact")


def test_among_reordered_editions_the_latin_title_wins_for_a_latin_album():
    result, _calls, _releases = _decide(
        _local(), _release(CHOSEN, SWAPPED, title=JAPANESE_TITLE),
        [_edition(CHOSEN, title=JAPANESE_TITLE), _edition(OTHER)], {OTHER: _release(OTHER, SWAPPED)})
    assert (result["release_mbid"], result["edition"]["match_quality"]) == (OTHER, "reordered")


def test_an_album_titled_in_another_script_keeps_its_own_scripts_edition_at_no_extra_request():
    result, calls, _releases = _decide(_local(), _release(CHOSEN, title=JAPANESE_TITLE), [_edition(SECOND)],
                                       {SECOND: _release(SECOND)}, title="ブック・オブ・ヘヴィ・メタル")
    assert result["release_mbid"] == CHOSEN
    assert [call[0] for call in calls] == ["lookup_release_group"]


def test_the_album_title_decides_the_script_not_a_track_title_in_another_one():
    titles = ["The Book of Heavy Metal (鋼の書)", *TITLES[1:]]
    result, _calls, _releases = _decide(
        _local(titles=titles), _release(CHOSEN, titles=titles, title=JAPANESE_TITLE),
        [_edition(CHOSEN, title=JAPANESE_TITLE), _edition(EXACT)], {EXACT: _release(EXACT, titles=titles)})
    assert result["release_mbid"] == EXACT


def test_an_exact_order_edition_is_preferred_over_the_reordered_one_first_chosen():
    result, calls, releases = _decide(
        _local(), _release(CHOSEN, SWAPPED), [_edition(CHOSEN), _edition(OTHER, 15), _edition(EXACT)],
        {EXACT: _release(EXACT)})
    assert (result["release_mbid"], result["edition"]) == (
        EXACT, {"match_quality": "order_exact", "track_pairing": [], "track_order_differs": False})
    assert EXACT in releases
    # One browse and only the same-length certain candidate's tracklist.
    assert [call[0] for call in calls] == ["lookup_release_group", "release_group_editions", "lookup_release_tracklist"]


def test_without_an_exact_edition_the_closest_keeps_its_pairing_and_the_note():
    result, _calls, _releases = _decide(
        _local(), _release(CHOSEN, SWAPPED), [_edition(CHOSEN), _edition(OTHER)],
        {OTHER: _release(OTHER, [*range(8), 9, 8, 11, 10])})
    assert result["release_mbid"] == CHOSEN
    assert result["edition"]["match_quality"] == "reordered"
    assert result["edition"]["track_order_differs"] is True
    assert len(result["edition"]["track_pairing"]) == 12


def test_an_edition_whose_tracks_differ_is_never_chosen_for_its_order():
    other_titles = ["Something Else"] * 12
    result, _calls, _releases = _decide(
        _local(), _release(CHOSEN, SWAPPED), [_edition(CHOSEN), _edition(OTHER)],
        {OTHER: _release(OTHER, titles=other_titles)})
    assert result["release_mbid"] == CHOSEN


def test_an_order_exact_choice_costs_no_extra_request():
    _result, calls, _releases = _decide(_local(), _release(CHOSEN), [], {})
    assert [call[0] for call in calls] == ["lookup_release_group"]


def test_a_spent_budget_keeps_the_first_choice():
    result, _calls, _releases = _decide(_local(), _release(CHOSEN, SWAPPED), [_edition(EXACT)],
                                        {EXACT: _release(EXACT)}, remaining=1)
    assert (result["release_mbid"], result["edition"]["match_quality"]) == (CHOSEN, "reordered")


def test_an_ambiguous_album_stores_no_pairing_and_the_note():
    seconds = SECONDS[:10] + [300, 301]
    local = [{**track, "title": f"Unknown {track['track_number']}", "duration_seconds": seconds[index]}
             if index >= 10 else track for index, track in enumerate(_local())]
    chosen = _release(CHOSEN)
    for index in (10, 11):
        chosen["media"][0]["tracks"][index]["length"] = seconds[21 - index] * 1000
    result, _calls, _releases = _decide(local, chosen, [_edition(CHOSEN)], {})
    assert result["edition"] == {"match_quality": "ambiguous", "track_pairing": [], "track_order_differs": True}


def test_only_a_certain_release_stores_its_edition_track_order():
    from datetime import datetime, timezone

    from music_app.services.musicbrainz_release_identity_postgres import _album_row

    edition = {"match_quality": "reordered", "track_pairing": [{"disc_number": 1, "track_number": 11,
                                                                "release_disc": 1, "release_position": 12}],
               "track_order_differs": True}
    now = datetime(2026, 11, 16, tzinfo=timezone.utc)
    stored = _album_row({"state": "release", "edition": edition}, {}, {}, now)
    assert (stored["match_quality"], stored["track_pairing"], stored["track_order_differs"]) == (
        "reordered", edition["track_pairing"], True)
    stored = _album_row({"state": "release_group", "edition": edition}, {}, {}, now)
    assert (stored["match_quality"], stored["track_pairing"], stored["track_order_differs"]) == (None, [], False)


def test_the_edition_browse_counts_audio_tracks_only():
    from music_app.services.musicbrainz_client import MusicBrainzClient

    def get_json(url, _agent):
        assert "release-group=" in url and "inc=media" in url
        return {"releases": [{"id": EXACT, "title": "The Book of Heavy Metal", "date": "2004-05-03", "media": [
            {"format": "CD", "track-count": 12}, {"format": "DVD-Video", "track-count": 5}]}]}, {"status": "network"}

    client = MusicBrainzClient(base_url="http://127.0.0.1:5050/ws/2", user_agent="Test", get_json=get_json)
    assert client.release_group_editions(GROUP)["releases"] == [
        {"id": EXACT, "date": "2004-05-03", "track_count": 12, "title": "The Book of Heavy Metal"}]


ORIGINAL, PSEUDO, LATIN = ("11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222",
                           "33333333-3333-4333-8333-333333333333")


def _browse_client(releases):
    from music_app.services.musicbrainz_client import MusicBrainzClient

    def get_json(url, _agent):
        if "/release?" in url:
            return {"releases": releases}, {}
        return {"media": [{"format": "CD", "tracks": [{"title": "Навигатор", "length": 200000}]}]}, {}

    return MusicBrainzClient(base_url="http://127.0.0.1:5050/ws/2", user_agent="Test", get_json=get_json)


def _browsed(mbid, *, date, status="Official", script="Cyrl"):
    return {"id": mbid, "date": date, "status": status, "text-representation": {"script": script},
            "media": [{"format": "CD", "track-count": 10}]}


def test_the_original_release_is_preferred_over_its_earlier_dated_pseudo_release():
    client = _browse_client([_browsed(PSEUDO, date="1995", status="Pseudo-Release", script="Latn"),
                             _browsed(ORIGINAL, date="1996")])
    assert client.release_group_tracks(GROUP, track_count=10)["release_id"] == ORIGINAL


def test_an_album_in_cyrillic_prefers_a_cyrillic_release_over_an_earlier_latin_edition():
    releases = [_browsed(LATIN, date="1995", script="Latn"), _browsed(ORIGINAL, date="1996")]
    assert _browse_client(releases).release_group_tracks(GROUP, track_count=10, non_latin=True)["release_id"] == ORIGINAL
    # A Latin-titled album keeps the earliest release.
    assert _browse_client(releases).release_group_tracks(GROUP, track_count=10)["release_id"] == LATIN


# Track artists where the tag lost them -------------------------------------------------

def _credited(release):
    for track in release["media"][0]["tracks"]:
        track["artist_credit"] = [{"name": f"Singer of {track['title']}", "artist_mbid": GROUP, "join_phrase": ""}]
    return release


def _lost(local):
    return [{**track, "artist": "??"} for track in local]


def test_a_reordered_album_takes_track_artists_through_its_stored_pairing():
    from music_app.services.musicbrainz_release_identity import display_track_artists

    release = _credited(_release(CHOSEN, SWAPPED))
    pairing = pair_tracks(_local(), release)["pairing"]
    shown = {item["track_number"]: item["artist"]
             for item in display_track_artists(_lost(_local()), release, pairing=pairing)}
    assert (shown[11], shown[12]) == ("Singer of The Mirror", "Singer of Only for the Night")


def test_a_paired_track_whose_title_differs_still_takes_its_partners_artist():
    from music_app.services.musicbrainz_release_identity import display_track_artists

    local = _lost(_local(titles=TITLES[:10] + ["Track 11", "Only for the Night"]))
    release = _credited(_release(CHOSEN, SWAPPED))
    pairing = pair_tracks(local, release)["pairing"]
    shown = {item["track_number"]: item["artist"] for item in display_track_artists(local, release, pairing=pairing)}
    assert shown[11] == "Singer of The Mirror"


def test_without_a_pairing_only_a_same_position_track_with_an_agreeing_title_is_used():
    from music_app.services.musicbrainz_release_identity import display_track_artists

    release = _credited(_release(CHOSEN, SWAPPED))
    shown = {item["track_number"]: item["artist"] for item in display_track_artists(_lost(_local()), release)}
    # Positions 11 and 12 hold the other title: no credit rather than the wrong one.
    assert 11 not in shown and 12 not in shown
    assert shown[1] == "Singer of The Book of Heavy Metal"


def test_the_edition_choice_hands_its_pairing_to_the_track_artists():
    release = _credited(_release(CHOSEN, SWAPPED))
    result, _calls, _releases = _decide(_lost(_local()), release, [_edition(CHOSEN)], {})
    shown = {item["track_number"]: item["artist"] for item in result["track_artists"]}
    assert shown[11] == "Singer of The Mirror"


def test_a_group_browse_reaches_the_edition_past_the_25th():
    from music_app.services.musicbrainz_client import MusicBrainzClient
    group = "00000000-0000-4000-8000-0000000000c1"
    editions = [{"id": f"00000000-0000-4000-8000-0000000003{n:02d}", "date": "2001",
                 "media": [{"track-count": 9 if n == 30 else 12}]} for n in range(40)]

    def get_json(url, _agent, **_kwargs):
        if "/release?" in url:
            limit = int(parse_qs(urlparse(url).query)["limit"][0])
            return {"releases": editions[:limit]}, OK
        return {"media": [{"tracks": [{"title": "Song", "length": 1000}]}]}, OK

    client = MusicBrainzClient(base_url="http://127.0.0.1:5050/ws/2", user_agent="Test", get_json=get_json)

    assert client.release_group_tracks(group, track_count=9)["release_id"] == editions[30]["id"]
    assert len(client.release_group_editions(group)["releases"]) == 40


def _pair(disc, number, release_disc, position):
    return {"disc_number": disc, "track_number": number, "release_disc": release_disc, "release_position": position}


def test_a_reordered_album_proposes_the_editions_number_for_each_moved_track_only():
    from music_app.services.musicbrainz_track_order import track_order_proposals

    pairing = [_pair(1, 8, 1, 8), _pair(1, 9, 1, 10), _pair(1, 10, 1, 11), _pair(1, 11, 1, 9)]
    assert track_order_proposals(pairing, one_disc=False) == [
        {"field": "track_number", "disc_number": 1, "track_number": 9, "current_value": "9", "proposed_value": "10",
         "extra": False},
        {"field": "track_number", "disc_number": 1, "track_number": 10, "current_value": "10", "proposed_value": "11",
         "extra": False},
        {"field": "track_number", "disc_number": 1, "track_number": 11, "current_value": "11", "proposed_value": "9",
         "extra": False}]


def test_a_track_moving_to_another_disc_also_gets_its_new_disc_in_the_same_album_proposal():
    from music_app.services.musicbrainz_track_order import track_order_proposals

    pairing = [_pair(1, 1, 1, 1), _pair(1, 2, 2, 1), _pair(2, 1, 1, 2), _pair(2, 2, 2, 2)]
    assert track_order_proposals(pairing, one_disc=False) == [
        {"field": "track_number", "disc_number": 1, "track_number": 2, "current_value": "2", "proposed_value": "1",
         "extra": False},
        {"field": "disc_number", "disc_number": 1, "track_number": 2, "current_value": "1", "proposed_value": "2",
         "extra": False},
        {"field": "track_number", "disc_number": 2, "track_number": 1, "current_value": "1", "proposed_value": "2",
         "extra": False},
        {"field": "disc_number", "disc_number": 2, "track_number": 1, "current_value": "2", "proposed_value": "1",
         "extra": False}]


def test_an_untagged_single_disc_album_moves_no_disc():
    from music_app.services.musicbrainz_track_order import track_order_proposals

    rows = track_order_proposals([_pair(0, 1, 1, 2), _pair(0, 2, 1, 1)], one_disc=False)
    assert [row["field"] for row in rows] == ["track_number", "track_number"]
    assert [row["disc_number"] for row in rows] == [0, 0], "the place is the local one"


def test_one_disc_of_a_larger_release_is_reordered_within_its_disc_only():
    from music_app.services.musicbrainz_track_order import track_order_proposals

    rows = track_order_proposals([_pair(1, 1, 2, 2), _pair(1, 2, 2, 1)], one_disc=True)
    assert [(row["field"], row["proposed_value"]) for row in rows] == [("track_number", "2"), ("track_number", "1")]


def test_an_untagged_disc_beside_a_tagged_one_moves_no_disc():
    # Disc 0 is its own disc there (0390): which release disc it stands for is not certain.
    from music_app.services.musicbrainz_track_order import track_order_proposals

    rows = track_order_proposals([_pair(0, 1, 2, 1), _pair(1, 1, 1, 1)], one_disc=False)
    assert rows == []


def test_an_album_whose_files_repeat_a_place_proposes_no_order():
    from music_app.services.musicbrainz_track_order import track_order_proposals

    # Two files tagged disc 1, track 3: a proposal could not say which of them it moves.
    assert track_order_proposals([_pair(1, 3, 1, 1), _pair(1, 3, 1, 2), _pair(1, 1, 1, 3)], one_disc=False) == []
    # An untagged disc beside a tagged one is another place, not a repeat.
    assert len(track_order_proposals([_pair(0, 1, 1, 2), _pair(1, 1, 1, 1)], one_disc=False)) == 1


# Order-differs suggestions (owner, 2026-12-16): every move waits for approval, one album proposal. ``extras``
# are the album's own tracks the edition lacks; ``disc_counts`` the edition's track count per release disc.
def test_an_edition_plus_local_extras_numbers_the_extras_after_the_edition_in_their_own_order():
    from music_app.services.musicbrainz_track_order import track_order_proposals

    # Five edition tracks, local files 1-7: local 3 and 6 are the album's own extras.
    pairing = [_pair(1, 1, 1, 2), _pair(1, 2, 1, 1), _pair(1, 4, 1, 3), _pair(1, 5, 1, 4), _pair(1, 7, 1, 5)]
    rows = track_order_proposals(pairing, one_disc=False, extras=[(1, 6), (1, 3)], disc_counts={1: 5})
    assert [(row["track_number"], row["proposed_value"], row["extra"]) for row in rows] == [
        (1, "2", False), (2, "1", False), (3, "6", True), (4, "3", False), (5, "4", False), (6, "7", True),
        (7, "5", False)]


def test_a_subset_takes_the_editions_numbers_and_keeps_the_gaps_and_its_extras_go_after_the_whole_edition():
    from music_app.services.musicbrainz_track_order import track_order_proposals

    # Edition tracks 1, 2 and 4 of 6 are here; 3, 5 and 6 are missing and are never closed up.
    pairing = [_pair(1, 1, 1, 2), _pair(1, 2, 1, 1), _pair(1, 3, 1, 4)]
    rows = track_order_proposals(pairing, one_disc=False, extras=[(1, 4)], disc_counts={1: 6})
    assert [(row["track_number"], row["proposed_value"], row["extra"]) for row in rows] == [
        (1, "2", False), (2, "1", False), (3, "4", False), (4, "7", True)]


def test_an_extra_already_in_its_place_is_not_moved():
    from music_app.services.musicbrainz_track_order import track_order_proposals

    rows = track_order_proposals([_pair(1, 1, 1, 2), _pair(1, 2, 1, 1)], one_disc=False,
                                 extras=[(1, 3)], disc_counts={1: 2})
    assert [row["extra"] for row in rows] == [False, False]


def test_an_extra_follows_its_disc_to_the_release_disc_it_stands_for():
    from music_app.services.musicbrainz_track_order import track_order_proposals

    # Local disc 2 holds release disc 1's tracks and one extra; local disc 1 holds release disc 2's.
    pairing = [_pair(1, 1, 2, 1), _pair(2, 1, 1, 1)]
    rows = track_order_proposals(pairing, one_disc=False, extras=[(2, 2)], disc_counts={1: 1, 2: 1})
    assert [(row["field"], row["disc_number"], row["track_number"], row["proposed_value"], row["extra"])
            for row in rows if row["extra"]] == [("disc_number", 2, 2, "1", True)]


def test_extras_on_a_disc_holding_two_release_discs_tracks_propose_no_order():
    from music_app.services.musicbrainz_track_order import track_order_proposals

    pairing = [_pair(1, 1, 1, 1), _pair(1, 2, 2, 1)]
    assert track_order_proposals(pairing, one_disc=False, extras=[(1, 3)], disc_counts={1: 1, 2: 1}) == []

