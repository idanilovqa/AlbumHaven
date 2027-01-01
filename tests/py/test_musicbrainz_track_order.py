"""Track order and matched edition: one test per rule, with negatives.

A track was paired by position with another song of its release. Hand-built in that shape: the same tracks
with two swapped, every duration distinct. Nothing calls MusicBrainz.
"""
from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import pytest

from music_app.services.musicbrainz_release_identity import _complete
from music_app.services.musicbrainz_track_order import pair_tracks
from tests.py.musicbrainz_test_mirror import OK

GROUP = "7c5e1b8a-0d2f-4a7e-9b1c-000000000001"
CHOSEN = "7c5e1b8a-0d2f-4a7e-9b1c-0000000000a1"
EXACT = "7c5e1b8a-0d2f-4a7e-9b1c-0000000000a2"
OTHER = "7c5e1b8a-0d2f-4a7e-9b1c-0000000000a3"
TITLES = ["The Book of Tin Lanterns", "Into the Lantern", "Let Me Drift", "Wanderers' Anthem", "No Harbour",
          "The Anvil Song", "T.I.D.E.", "Unbroken Rope", "Weary", "Chasing the Comet", "The Glass Pond",
          "Only for the Tide"]
SECONDS = [262, 228, 251, 305, 219, 244, 237, 268, 276, 233, 290, 315]


def _in_place(count):
    """Every pair of an album whose files are the release's tracks in place, lengths equal."""
    return [{"disc_number": 1, "track_number": number, "release_disc": 1, "release_position": number,
             "length_delta_s": 0.0, "joined": False} for number in range(1, count + 1)]


def _local(order=range(12), titles=TITLES):
    return [{"title": titles[index], "duration_seconds": SECONDS[index], "disc_number": 1, "track_number": number}
            for number, index in enumerate(order, start=1)]


def _release(release_id, order=range(12), titles=TITLES, title="The Book of Tin Lanterns", status="Official"):
    return {"id": release_id, "title": title, "status": status, "release_group_id": GROUP, "artist_credit": [], "media": [{
        "position": 1, "title": None, "track_count": 12,
        "tracks": [{"position": number, "title": titles[index], "length": SECONDS[index] * 1000, "artist_credit": []}
                   for number, index in enumerate(order, start=1)]}]}


def _two_discs(release_id):
    release = _release(release_id)
    tracks = release["media"][0]["tracks"]
    release["media"] = [{"position": 1, "title": None, "track_count": 6, "tracks": tracks[:6]},
                        {"position": 2, "title": None, "track_count": 6,
                         "tracks": [{**track, "position": number} for number, track in enumerate(tracks[6:], start=1)]}]
    return release


# MusicBrainz lists "Only for the Tide" before "The Glass Pond"; the local files the reverse.
SWAPPED = [*range(10), 11, 10]


# Pairing -------------------------------------------------------------------------------

def test_a_flat_album_of_a_multi_disc_release_keeps_every_pair_with_its_release_disc():
    # One folder, no disc tags, numbered 1-12: Edits Queue proposes each track's disc from this.
    paired = pair_tracks(_local(), _two_discs(CHOSEN))
    assert paired["quality"] == "order_exact"
    assert [(item["disc_number"], item["track_number"], item["release_disc"], item["release_position"])
            for item in paired["pairing"]] == [(1, number, 1 if number <= 6 else 2, (number - 1) % 6 + 1)
                                               for number in range(1, 13)]
    local = [{**track, "disc_number": 1 if track["track_number"] <= 6 else 2,
              "track_number": (track["track_number"] - 1) % 6 + 1} for track in _local()]
    assert all(item["disc_number"] == item["release_disc"] for item in pair_tracks(local, _two_discs(CHOSEN))["pairing"]), \
        "disc tags already in place"


def test_the_same_order_is_order_exact_and_stores_every_pair_in_place():
    assert pair_tracks(_local(), _release(CHOSEN)) == {"quality": "order_exact", "pairing": _in_place(12), "aligned": 12,
                                                       "unpaired": [], "missing": [], "unconfirmed": [], "cause": None}


def test_dream_evil_the_mirror_pairs_by_content_not_by_position():
    paired = pair_tracks(_local(), _release(CHOSEN, SWAPPED))
    assert paired["quality"] == "reordered"
    assert {(row["track_number"], row["release_position"]) for row in paired["pairing"]} >= {(11, 12), (12, 11)}
    assert all(row["disc_number"] == row["release_disc"] == 1 for row in paired["pairing"])
    assert len(paired["pairing"]) == 12


def test_duration_pairs_a_track_whose_title_differs_when_it_is_unambiguous():
    titles = TITLES[:10] + ["Track 11", "Only for the Tide"]
    paired = pair_tracks(_local(titles=titles), _release(CHOSEN, SWAPPED))
    assert paired["quality"] == "reordered"
    assert {"disc_number": 1, "track_number": 11, "release_disc": 1, "release_position": 12} in [
        {key: item[key] for key in ("disc_number", "track_number", "release_disc", "release_position")}
        for item in paired["pairing"]]


def test_leftovers_that_each_fit_within_3_seconds_pair_in_order():
    # Local 300/301 s against the release's 301/300 s: each fits both, so their order decides.
    seconds = SECONDS[:10] + [300, 301]
    local = [{**track, "title": f"Unknown {track['track_number']}", "duration_seconds": seconds[index]}
             if index >= 10 else track for index, track in enumerate(_local())]
    release = _release(CHOSEN)
    for index in (10, 11):
        release["media"][0]["tracks"][index]["length"] = seconds[21 - index] * 1000
    paired = pair_tracks(local, release)
    assert (paired["quality"], paired["aligned"], paired["unpaired"], paired["missing"]) == ("order_exact", 12, [], [])
    assert [(item["track_number"], item["release_position"]) for item in paired["pairing"]] == [(n, n) for n in range(1, 13)]
    # The negative: a leftover 4 s off pairs with nothing; the rest stay in order, it at its slot.
    local[11]["duration_seconds"] = 304
    paired = pair_tracks(local, release)
    assert (paired["quality"], paired["unpaired"]) == ("order_exact", [11])


def test_a_title_mismatch_with_no_duration_within_tolerance_stays_unpaired_and_keeps_its_certain_pairs():
    local = _local(titles=TITLES[:10] + ["Unknown", "Only for the Tide"])
    local[10]["duration_seconds"] = 100
    paired = pair_tracks(local, _release(CHOSEN))
    assert (paired["quality"], paired["unpaired"]) == ("order_exact", [10])
    assert [(item["track_number"], item["release_position"]) for item in paired["pairing"]] == [
        (number, number) for number in range(1, 13) if number != 11]


def test_a_near_title_pairs_its_mutual_best_leftover_where_a_title_pairs_length_agrees():
    # "Anvil Song" names "The Anvil Song"; "Chasing Comets" is "Chasing the Comet" reworded. Both files run
    # 5 s long: past a length-only fit, within a title pair's 3 %.
    titles = TITLES[:5] + ["Anvil Song"] + TITLES[6:9] + ["Chasing Comets"] + TITLES[10:]
    local = [{**track, "duration_seconds": track["duration_seconds"] + (5 if index in (5, 9) else 0)}
             for index, track in enumerate(_local(titles=titles))]
    assert pair_tracks(local, _release(CHOSEN))["quality"] == "order_exact"
    # The negative: 20 s off, a near title is another recording.
    local[9]["duration_seconds"] += 15
    assert pair_tracks(local, _release(CHOSEN))["unpaired"] == [9]


def test_a_near_title_never_pairs_another_part_number():
    titles = [*TITLES[:11], "Only for the Tide Part III"]
    remote = [*TITLES[:11], "Only for the Tide Part I"]
    local = [{**track, "duration_seconds": track["duration_seconds"] + (5 if index == 11 else 0)}
             for index, track in enumerate(_local(titles=titles))]
    paired = pair_tracks(local, _release(CHOSEN, titles=remote))
    assert (paired["quality"], paired["unpaired"]) == ("order_exact", [11])
    # The same part number in another spelling is the same song.
    local[11]["title"] = "Only for the Tide, Pt. 1"
    assert pair_tracks(local, _release(CHOSEN, titles=remote))["quality"] == "order_exact"


# Edition choice ------------------------------------------------------------------------

class _Mirror:
    """The resolver's budgeted mirror, replaying hand-built answers."""

    def __init__(self, editions, tracklists, remaining=100, group_date=None, translates=()):
        self.remaining, self.calls, self.asking, self.refused = remaining, [], None, set()
        self._editions, self._tracklists, self._group_date = editions, tracklists, group_date
        self._translates = list(translates)

    def call(self, method, *args, **_kwargs):
        if self.remaining <= 0:
            self.refused.add(self.asking)
            return None
        self.remaining -= 1
        self.calls.append((method, *args))
        if method == "lookup_release_group":
            return {"classification": "complete", "release_group": {
                "id": GROUP, "title": "The Book of Tin Lanterns", "first_release_date": self._group_date}}
        if method == "release_group_editions":
            return {"classification": "complete", "releases": self._editions}
        if method == "lookup_release_transliteration":
            return {"classification": "complete", "transliteration_mbid": None, "language": "",
                    "translates": self._translates}
        if method == "lookup_release_tracklist":
            return {"classification": "complete", "release": self._tracklists[args[0]]}
        raise AssertionError(method)


def _decide(local, chosen, editions, tracklists, *, remaining=100, title="The Book of Tin Lanterns", year=None,
            names=(), disc_position=None, group_date=None, translates=()):
    result = {"local_album_id": 1, "local_title": title, "state": "release",
              "release_group_mbid": GROUP, "release_mbid": CHOSEN, "disc_position": disc_position, "signals": [],
              "diagnostic": None}
    mirror = _Mirror(editions, tracklists, remaining, group_date, translates)
    outcome = _complete([{"id": 1, "title": title, "year": year, "tracks": local}], [result], mirror,
                        {CHOSEN: chosen}, names=names)
    return outcome["albums"][0], mirror.calls, outcome["releases"]


def _edition(release_id, count=12, date="2004", title="The Book of Tin Lanterns", order=range(12), titles=TITLES,
             credit=()):
    """A release as the group browse lists it: its audio tracks with lengths and recordings."""
    tracks = [{"position": number, "title": titles[index], "length": SECONDS[index] * 1000,
               "recording_id": f"rec-{index}"} for number, index in enumerate(list(order)[:count], start=1)]
    tracks += [{"position": number, "title": f"Bonus {number}", "length": 200_000, "recording_id": f"bonus-{number}"}
               for number in range(len(tracks) + 1, count + 1)]
    return {"id": release_id, "track_count": count, "date": date, "title": title,
            "artist_credit": [{"name": name, "artist_mbid": None, "join_phrase": ""} for name in credit],
            "media": [{"position": 1, "tracks": tracks}]}


# A Japanese edition's title: its own script, then the original after "=".
JAPANESE_TITLE = "ブック・オブ・ティン・ランタン = The Book of Tin Lanterns"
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
        _local(), _release(CHOSEN, title=JAPANESE_TITLE),
        [_edition(CHOSEN, title=JAPANESE_TITLE), _edition(OTHER, order=SWAPPED)], {OTHER: _release(OTHER, SWAPPED)})
    assert (result["release_mbid"], result["edition"]["match_quality"]) == (CHOSEN, "order_exact")


def test_among_reordered_editions_the_latin_title_wins_for_a_latin_album():
    result, _calls, _releases = _decide(
        _local(), _release(CHOSEN, SWAPPED, title=JAPANESE_TITLE),
        [_edition(CHOSEN, title=JAPANESE_TITLE), _edition(OTHER, order=SWAPPED)], {OTHER: _release(OTHER, SWAPPED)})
    assert (result["release_mbid"], result["edition"]["match_quality"]) == (OTHER, "reordered")


def test_an_album_titled_in_another_script_keeps_its_own_scripts_edition_at_no_extra_request():
    result, calls, _releases = _decide(_local(), _release(CHOSEN, title=JAPANESE_TITLE), [_edition(SECOND)],
                                       {SECOND: _release(SECOND)}, title="ブック・オブ・ティン・ランタン")
    assert result["release_mbid"] == CHOSEN
    assert [call[0] for call in calls] == ["lookup_release_group", "release_group_editions"]


def test_the_album_title_decides_the_script_not_a_track_title_in_another_one():
    titles = ["The Book of Tin Lanterns (錫の書)", *TITLES[1:]]
    result, _calls, _releases = _decide(
        _local(titles=titles), _release(CHOSEN, titles=titles, title=JAPANESE_TITLE),
        [_edition(CHOSEN, title=JAPANESE_TITLE, titles=titles), _edition(EXACT, titles=titles)],
        {EXACT: _release(EXACT, titles=titles)})
    assert result["release_mbid"] == EXACT


def test_an_exact_order_edition_is_preferred_over_the_reordered_one_first_chosen():
    result, calls, releases = _decide(
        _local(), _release(CHOSEN, SWAPPED), [_edition(CHOSEN, order=SWAPPED), _edition(OTHER, 15), _edition(EXACT)],
        {EXACT: _release(EXACT)})
    assert (result["release_mbid"], result["edition"]) == (
        EXACT, {"match_quality": "order_exact", "track_pairing": _in_place(12), "track_order_differs": False,
                "unpaired_release_positions": [], "track_order_cause": None, "no_matching_edition": False, "file_runs": [],
                # Every release listed has the same songs.
                "placement": "none", "own_tracks": []})
    assert EXACT in releases
    # One browse, then only the chosen edition's whole release.
    assert [call[0] for call in calls] == ["lookup_release_group", "release_group_editions", "lookup_release_tracklist"]


def test_without_an_exact_edition_the_closest_keeps_its_pairing_and_the_note():
    result, _calls, _releases = _decide(
        _local(), _release(CHOSEN, SWAPPED), [_edition(CHOSEN, order=SWAPPED),
                                              _edition(OTHER, order=[*range(8), 9, 8, 11, 10])],
        {OTHER: _release(OTHER, [*range(8), 9, 8, 11, 10])})
    assert result["release_mbid"] == CHOSEN
    assert result["edition"]["match_quality"] == "reordered"
    assert result["edition"]["track_order_differs"] is True
    assert len(result["edition"]["track_pairing"]) == 12


def test_an_edition_whose_tracks_differ_is_never_chosen_for_its_order():
    other_titles = ["Something Else"] * 12
    result, _calls, _releases = _decide(
        _local(), _release(CHOSEN, SWAPPED), [_edition(CHOSEN, order=SWAPPED), _edition(OTHER, titles=other_titles)],
        {OTHER: _release(OTHER, titles=other_titles)})
    assert result["release_mbid"] == CHOSEN


def test_an_order_exact_choice_costs_one_group_browse_and_no_tracklist():
    _result, calls, _releases = _decide(_local(), _release(CHOSEN), [_edition(CHOSEN), _edition(EXACT)], {})
    assert [call[0] for call in calls] == ["lookup_release_group", "release_group_editions"]


def test_a_spent_budget_keeps_the_first_choice():
    result, _calls, _releases = _decide(_local(), _release(CHOSEN, SWAPPED), [_edition(EXACT)],
                                        {EXACT: _release(EXACT)}, remaining=2)
    assert (result["release_mbid"], result["edition"]["match_quality"]) == (CHOSEN, "reordered")


def test_an_ambiguous_album_stores_its_certain_pairs_and_the_note():
    # The first two files are swapped, and the last file's title and length are another song's:
    # beside a moved pair, the leftover can't be placed.
    local = _local([1, 0, *range(2, 10), 11, 10], titles=TITLES[:10] + ["Unknown", "Only for the Tide"])
    local[11]["duration_seconds"] = 100
    result, _calls, _releases = _decide(local, _release(CHOSEN), [_edition(CHOSEN)], {})
    edition = result["edition"]
    assert (edition["match_quality"], edition["track_order_differs"]) == ("ambiguous", True)
    assert [item["track_number"] for item in edition["track_pairing"]] == list(range(1, 12))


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
        return {"releases": [{"id": EXACT, "title": "The Book of Tin Lanterns", "date": "2004-05-03", "status": "Official", "media": [
            {"format": "CD", "track-count": 12}, {"format": "DVD-Video", "track-count": 5}]}]}, {"status": "network"}

    client = MusicBrainzClient(base_url="http://127.0.0.1:5050/ws/2", user_agent="Test", get_json=get_json)
    assert client.release_group_editions(GROUP)["releases"] == [
        {"id": EXACT, "date": "2004-05-03", "status": "Official", "track_count": 12, "title": "The Book of Tin Lanterns", "disambiguation": None,
         "artist_credit": [],
         "media": [{"position": 0, "tracks": []}]}]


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



def test_the_closest_releases_tracks_come_from_the_one_group_browse_the_edition_choice_reads():
    from music_app.services.musicbrainz_client import MusicBrainzClient

    urls = []
    releases = [{**_browsed(ORIGINAL, date="1996"), "media": [{"format": "CD", "track-count": 2, "tracks": [
        {"title": "Навигатор", "length": 200000}, {"title": "[data track]", "length": 1000}]}]},
                {**_browsed(LATIN, date="1997"), "media": [{"format": "CD", "track-count": 5, "tracks": []}]}]

    def get_json(url, _agent):
        urls.append(url)
        return {"releases": releases, "release-count": 2}, {}

    client = MusicBrainzClient(base_url="http://127.0.0.1:5050/ws/2", user_agent="Test", get_json=get_json)
    assert client.release_group_tracks(GROUP, track_count=1) == {
        "classification": "complete", "release_id": ORIGINAL, "other_releases": True,
        "tracks": [{"title": "Навигатор", "length": 200000}]}
    assert [edition["id"] for edition in client.release_group_editions(GROUP)["releases"]] == [ORIGINAL, LATIN]
    # No lookup of the closest release: one browse URL, asked again by the edition choice (the
    # HTTP layer's cache answers that one).
    assert len(urls) == 2 and urls[0] == urls[1] and "/release?" in urls[0]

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
    assert (shown[11], shown[12]) == ("Singer of The Glass Pond", "Singer of Only for the Tide")


def test_a_paired_track_whose_title_differs_still_takes_its_partners_artist():
    from music_app.services.musicbrainz_release_identity import display_track_artists

    local = _lost(_local(titles=TITLES[:10] + ["Track 11", "Only for the Tide"]))
    release = _credited(_release(CHOSEN, SWAPPED))
    pairing = pair_tracks(local, release)["pairing"]
    shown = {item["track_number"]: item["artist"] for item in display_track_artists(local, release, pairing=pairing)}
    assert shown[11] == "Singer of The Glass Pond"


def test_without_a_pairing_only_a_same_position_track_with_an_agreeing_title_is_used():
    from music_app.services.musicbrainz_release_identity import display_track_artists

    release = _credited(_release(CHOSEN, SWAPPED))
    shown = {item["track_number"]: item["artist"] for item in display_track_artists(_lost(_local()), release)}
    # Positions 11 and 12 hold the other title: no credit rather than the wrong one.
    assert 11 not in shown and 12 not in shown
    assert shown[1] == "Singer of The Book of Tin Lanterns"


def test_the_edition_choice_hands_its_pairing_to_the_track_artists():
    release = _credited(_release(CHOSEN, SWAPPED))
    result, _calls, _releases = _decide(_lost(_local()), release, [_edition(CHOSEN)], {})
    shown = {item["track_number"]: item["artist"] for item in result["track_artists"]}
    assert shown[11] == "Singer of The Glass Pond"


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


# Order-differs suggestions: every move waits for approval, one album proposal. ``extras``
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


# Lengths check title pairs (a misnamed file is another song) --------------------------------

def test_a_track_named_as_another_song_pairs_by_its_length_and_takes_that_title():
    titles = list(TITLES)
    titles[2], titles[3] = titles[3], titles[2]  # the files' audio is in order; two names are swapped
    paired = pair_tracks(_local(titles=titles), _release(CHOSEN))
    assert paired["quality"] == "order_exact"
    assert [(row["track_number"], row["release_position"]) for row in paired["pairing"]][2:4] == [(3, 3), (4, 4)]


def test_a_title_pair_whose_length_fits_no_track_stays_unpaired():
    local = _local()
    local[4]["duration_seconds"] = 600
    assert pair_tracks(local, _release(CHOSEN))["unpaired"] == [4]


def test_a_misnamed_track_fitting_two_lengths_is_ambiguous():
    local, release = _local(titles=TITLES[:4] + ["Let Me Drift"] + TITLES[5:]), _release(CHOSEN)
    for index in (4, 2):
        release["media"][0]["tracks"][index]["length"] = 219_000
    local[2]["duration_seconds"] = 251
    assert pair_tracks(local, release)["quality"] == "ambiguous"


def test_a_title_pair_with_an_unknown_length_pairs_by_title_alone():
    release = _release(CHOSEN, SWAPPED)
    for track in release["media"][0]["tracks"]:
        track["length"] = None
    paired = pair_tracks(_local(), release)
    assert paired["quality"] == "reordered"
    assert {(row["track_number"], row["release_position"]) for row in paired["pairing"]} >= {(11, 12), (12, 11)}


def test_part_markers_agree_in_any_form_and_numeral():
    from music_app.services.musicbrainz_track_order import same_track_title

    assert same_track_title("Barque Of Millions (Amduat), Pt.1", "Barque of Millions (Amduat pt. I)")
    assert same_track_title("Rebellion (Dying Reign), Part 3", "Rebellion (Dying Reign pt. III)")
    assert not same_track_title("Barque Of Millions (Amduat), Pt.2", "Barque of Millions (Amduat pt. III)")
    # A part spelled out, its subtitle in brackets or after a colon.
    assert same_track_title("Harborline, Part One (Lift)", "Harborline, Part 1: Lift")
    assert same_track_title("Harborline, Part Four (Northern Lamp)", "Harborline, Pt. IV: Northern Lamp")
    assert not same_track_title("Harborline, Part One (Lift)", "Harborline, Part 2: Lift")
    # A digit may follow the marker directly ("pt1"); a letter never does ("Parti", "Party").
    assert same_track_title("Harborline, pt1", "Harborline, Part 1")
    assert not same_track_title("Harborline, pt1", "Harborline, Part 2")
    from music_app.services.musicbrainz_evidence import part_form
    assert (part_form("harbor parti"), part_form("party one")) == ("harbor parti", "party one")


def test_a_track_whose_title_loosely_names_another_track_never_pairs_by_length_alone():
    # Local "Wanderers' Anthem, Pt.2" has the length of release track 5 ("Farewell"), but its
    # title is a part of release track 4's song: it is another song, never paired by length.
    titles = TITLES[:3] + ["Wanderers' Anthem (pt. I)", "Farewell"] + TITLES[5:]
    local = _local(titles=titles)
    local[4]["title"] = "Wanderers' Anthem, Pt.2"
    assert pair_tracks(local, _release(CHOSEN, titles=titles))["unpaired"] == [4]
    local[4]["title"] = "Track 5"
    assert pair_tracks(local, _release(CHOSEN, titles=titles))["quality"] == "order_exact", "no loose counterpart"


def test_lengths_consistently_offset_with_every_title_agreeing_pair_in_order_and_mark_lengths_differ():
    from music_app.services.musicbrainz_evidence import album_level, album_signals

    local = [{**track, "duration_seconds": track["duration_seconds"] - 19 - index % 3}
             for index, track in enumerate(_local())]
    release = _release(CHOSEN)
    assert pair_tracks(local, release)["quality"] == "order_exact"
    signals = album_signals({"tracks": local}, {"tracks": release["media"][0]["tracks"]})
    assert {"track_list", "track_count", "lengths_differ"} <= signals and "durations" not in signals
    assert album_level("exact", signals) == "strong"


# Among editions that fit equally well: local order, then the local title, credit and year -------

def _credited_release(release_id, credit, title="The Book of Tin Lanterns", order=range(12)):
    release = _release(release_id, order, title=title)
    release["artist_credit"] = [{"name": name, "artist_mbid": None, "join_phrase": ""} for name in credit]
    return release


def test_an_edition_credited_as_the_album_artist_tag_wins_over_an_abbreviation():
    result, _calls, releases = _decide(
        _local(), _credited_release(CHOSEN, ["VF"]),
        [_edition(CHOSEN, credit=["VF"]), _edition(EXACT, credit=["Vela Fraternity"])],
        {EXACT: _credited_release(EXACT, ["Vela Fraternity"])}, names=("Vela Fraternity", "Vela Fraternity"))
    assert result["release_mbid"] == EXACT and EXACT in releases


def test_then_an_edition_credited_as_the_musicbrainz_artists_own_name():
    result, _calls, _releases = _decide(
        _local(), _credited_release(CHOSEN, ["VF"]),
        [_edition(CHOSEN, credit=["VF"]), _edition(EXACT, credit=["Vela Fraternity"])],
        {EXACT: _credited_release(EXACT, ["Vela Fraternity"])}, names=("The Vela Fraternity", "Vela Fraternity"))
    assert result["release_mbid"] == EXACT


def test_a_closer_credit_never_outranks_the_local_order_or_a_better_fit():
    reordered = _decide(
        _local(), _credited_release(CHOSEN, ["VF"]),
        [_edition(CHOSEN, credit=["VF"]), _edition(EXACT, order=SWAPPED, credit=["Vela Fraternity"])],
        {EXACT: _credited_release(EXACT, ["Vela Fraternity"], order=SWAPPED)}, names=("Vela Fraternity",))[0]
    assert reordered["release_mbid"] == CHOSEN
    longer = _edition(EXACT, credit=["Vela Fraternity"])
    for track in longer["media"][0]["tracks"]:
        track["length"] += 20_000  # no lengths agree: a worse fit
    assert _decide(_local(), _credited_release(CHOSEN, ["VF"]), [_edition(CHOSEN, credit=["VF"]), longer],
                   {EXACT: _credited_release(EXACT, ["Vela Fraternity"])},
                   names=("Vela Fraternity",))[0]["release_mbid"] == CHOSEN


def test_an_edition_titled_as_the_album_wins_then_the_earliest_whatever_the_tags_year():
    result, _calls, _releases = _decide(
        _local(), _release(CHOSEN, title="Univers Book"),
        [_edition(CHOSEN, title="Univers Book", date="1977"), _edition(OTHER, title="1313", date="1984"),
         _edition(EXACT, title="1313", date="1989"), _edition(SECOND, title="Univers Book", date="1989")],
        {OTHER: _release(OTHER, title="1313")}, title="1313", year=1989)
    assert result["release_mbid"] == OTHER


def test_the_exactly_written_title_wins_over_one_equal_once_folded():
    local_title = "A Book Of Metal – Step 2"
    result, _calls, _releases = _decide(
        _local(), _release(CHOSEN, title="A Book of Metal"),
        [_edition(CHOSEN, title="A Book of Metal"), _edition(OTHER, title="A Book of Metal: Step 2"),
         _edition(SECOND, title="A Book of Metal – Step 2"), _edition(EXACT, title=local_title)],
        {EXACT: _release(EXACT, title=local_title)}, title=local_title)
    assert result["release_mbid"] == EXACT


def test_a_plain_titled_edition_replaces_a_special_edition_in_the_same_order():
    result, _calls, _releases = _decide(
        _local(), _release(CHOSEN, SWAPPED, title="The Book of Tin Lanterns (special edition)"),
        [_edition(CHOSEN, order=SWAPPED, title="The Book of Tin Lanterns (special edition)"),
         _edition(EXACT, order=SWAPPED)], {EXACT: _release(EXACT, SWAPPED)})
    assert (result["release_mbid"], result["edition"]["match_quality"]) == (EXACT, "reordered")


def test_one_disc_of_a_larger_release_keeps_its_release():
    disc = _release(CHOSEN)
    result, _calls, _releases = _decide(_local(), disc, [_edition(CHOSEN, title="Other"), _edition(EXACT)],
                                        {EXACT: _release(EXACT)}, disc_position=1)
    assert result["release_mbid"] == CHOSEN


# The release group's editions, stored once per group -----------------------------------

def test_the_group_browse_is_kept_once_per_group_with_titles_credits_and_track_titles_by_recording():
    renamed = _edition(OTHER, title="Tin Lantern Book", credit=["Vela", "Guest"])
    renamed["artist_credit"][0]["join_phrase"] = " & "
    result = {"local_album_id": 1, "local_title": "The Book of Tin Lanterns", "state": "release",
              "release_group_mbid": GROUP, "release_mbid": CHOSEN, "disc_position": None, "signals": [],
              "diagnostic": None}
    twin = {**result, "local_album_id": 2}
    mirror = _Mirror([_edition(CHOSEN, credit=["Vela"]), renamed], {})
    album = {"id": 1, "title": "The Book of Tin Lanterns", "tracks": _local()}
    outcome = _complete([album, {**album, "id": 2}], [result, twin], mirror, {CHOSEN: _release(CHOSEN)})
    assert [call[0] for call in mirror.calls].count("release_group_editions") == 1, "one browse for both albums"
    [first, second] = outcome["group_editions"][GROUP]
    assert (first["release_mbid"], first["title"], second["title"]) == (CHOSEN, "The Book of Tin Lanterns",
                                                                      "Tin Lantern Book")
    assert second["artist_credit"] == [{"name": "Vela", "artist_mbid": None, "join_phrase": " & "},
                                       {"name": "Guest", "artist_mbid": None, "join_phrase": ""}]
    assert len(first["tracks"]) == 12 and first["tracks"]["1:2"] == ["rec-1", "Into the Lantern"]
    assert all(len(pair) == 2 for pair in second["tracks"].values()), "the recording and title only, no lengths"


def test_without_the_group_browse_nothing_is_kept_for_the_group():
    result, _calls, _releases = _decide(_local(), _release(CHOSEN), [_edition(EXACT)], {}, remaining=1)
    assert result["release_mbid"] == CHOSEN


# The one-time editions backfill (0408) ------------------------------------------------

class _BackfillRepository:
    def __init__(self, groups):
        self.groups, self.finished = groups, []

    def release_group_editions_batch(self, *, limit, observed_at):
        return {"library_id": 7, "groups": self.groups[:limit]} if self.groups is not None else None

    def finish_release_group_editions_batch(self, **kwargs):
        self.finished.append(kwargs)
        return {"checked": kwargs["checked"], "total": 2, "requeued": len(kwargs["requeue_artist_ids"]),
                "completed": kwargs["completed"]}


class _BrowseClient:
    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def release_group_editions(self, mbid):
        self.calls.append(mbid)
        return self.answers.get(mbid, {"classification": "rate_limited"})


def _backfill_album(artist_id, release, name="Vela Fraternity"):
    return {"id": artist_id, "artist_id": artist_id, "title": "The Book of Tin Lanterns", "year": None,
            "tracks": _local(), "release_mbid": release, "local_name": name, "canonical_name": name}


def test_the_backfill_stores_each_group_once_and_requeues_only_an_artist_whose_release_would_change():
    from music_app.services.musicbrainz_release_identity import backfill_release_group_editions

    other_group = "7c5e1b8a-0d2f-4a7e-9b1c-000000000002"
    repository = _BackfillRepository([
        {"release_group_mbid": GROUP, "albums": [_backfill_album(11, CHOSEN), _backfill_album(12, EXACT)]},
        {"release_group_mbid": other_group, "albums": [_backfill_album(13, SECOND)]}])
    editions = [_edition(CHOSEN, credit=["VF"]), _edition(EXACT, credit=["Vela Fraternity"])]
    client = _BrowseClient({GROUP: {"classification": "complete", "releases": editions},
                            other_group: {"classification": "complete", "releases": [_edition(SECOND)]}})

    progress = backfill_release_group_editions(repository, client, observed_at=None, limit=20)

    assert client.calls == [GROUP, other_group], "one browse per group"
    [finished] = repository.finished
    assert finished["requeue_artist_ids"] == [11], "only the album the credit tie-break moves"
    assert set(finished["editions"]) == {GROUP, other_group} and finished["after"] == other_group
    assert progress == {"checked": 2, "total": 2, "requeued": 1, "completed": True}


def test_a_group_musicbrainz_does_not_answer_stops_the_batch_without_completing_it():
    from music_app.services.musicbrainz_release_identity import backfill_release_group_editions

    other_group = "7c5e1b8a-0d2f-4a7e-9b1c-000000000002"
    repository = _BackfillRepository([{"release_group_mbid": GROUP, "albums": []},
                                      {"release_group_mbid": other_group, "albums": []}])
    client = _BrowseClient({GROUP: {"classification": "complete", "releases": []}})

    progress = backfill_release_group_editions(repository, client, observed_at=None, limit=20)

    assert (repository.finished[0]["checked"], repository.finished[0]["after"]) == (1, GROUP)
    assert progress["completed"] is False
    assert backfill_release_group_editions(_BackfillRepository(None), client, observed_at=None) is None


def test_a_work_title_shared_by_several_release_tracks_is_left_out_when_titles_are_compared():
    from music_app.services.musicbrainz_evidence import album_signals

    works = [f"Book of Vela : {title}" if index < 8 else f"Two Pieces: {title}" for index, title in enumerate(TITLES)]
    release = _release(CHOSEN, titles=works)
    assert pair_tracks(_local(), release)["quality"] == "order_exact"
    assert "track_list" in album_signals({"tracks": _local()}, {"tracks": release["media"][0]["tracks"]})
    # A title before a colon on one track only is that track's own title, never a work's.
    single = _release(CHOSEN, titles=["Prelude: " + TITLES[0], *TITLES[1:]])
    assert pair_tracks(_local(titles=["Something Else", *TITLES[1:]]), single)["quality"] == "order_exact"
    assert not pair_tracks([{"title": TITLES[0], "duration_seconds": 1, "track_number": 1}],
                           _release(CHOSEN, titles=["Prelude: Other", *TITLES[1:]]))["pairing"]


def test_a_title_pair_holds_within_three_percent_of_its_length_while_length_alone_needs_three_seconds():
    # Another transfer: every other local track 2.5 % shorter, so no one offset fits them all.
    local = [{**track, "duration_seconds": round(track["duration_seconds"] * (0.975 if index % 2 else 1))}
             for index, track in enumerate(_local())]
    assert pair_tracks(local, _release(CHOSEN))["quality"] == "order_exact"
    # Without its title, such a track is never paired by length.
    local[3]["title"] = "Track 4"
    assert pair_tracks(local, _release(CHOSEN))["unpaired"] == [3]


def test_a_track_named_like_the_first_part_of_a_joined_release_track_pairs_with_it_when_shorter():
    # The release joins a hidden song to the last track ("… / Hidden Song"); the file holds the
    # first song only, so it is shorter.
    titles = TITLES[:11] + ["Only for the Tide / Hidden Song"]
    release = _release(CHOSEN, titles=titles)
    release["media"][0]["tracks"][11]["length"] = (SECONDS[11] + 300) * 1000
    assert pair_tracks(_local(), release)["quality"] == "order_exact"
    # Longer than the joined track, it is another file.
    local = _local()
    local[11]["duration_seconds"] = SECONDS[11] + 400
    assert pair_tracks(local, release)["unpaired"] == [11]
    # A file that has its own same-titled release track keeps it.
    titles = TITLES[:10] + ["Only for the Tide", "Only for the Tide / Hidden Song"]
    release = _release(CHOSEN, titles=titles)
    release["media"][0]["tracks"][11]["length"] = (SECONDS[11] + 300) * 1000
    local = _local(titles=titles[:11] + ["Hidden Song"])
    local[10]["duration_seconds"] = SECONDS[10]
    paired = pair_tracks(local, release)
    assert [(item["track_number"], item["release_position"]) for item in paired["pairing"]][10] == (11, 11)


def test_a_bracketed_title_in_another_script_is_the_track_title_too():
    from music_app.services.musicbrainz_track_order import same_track_title

    assert same_track_title("Зима", "Winter (Зима)")
    assert same_track_title("Winter", "Winter (Зима)")
    assert not same_track_title("Live", "Winter (Live)"), "a bracket in the same script is no title"


def test_a_latin_spelling_of_a_greek_title_agrees_with_it():
    from music_app.services.musicbrainz_evidence import album_signals
    from music_app.services.musicbrainz_track_order import same_track_title

    for local, remote in [("Skitali", "Σκυτάλη"), ("Ahortagho Skili", "Αχόρταγο σκυλί"),
                          ("Thalassa Mou", "Θάλασσα μου"), ("Kalokairi Mas - Our summer", "Καλοκαίρι μας")]:
        assert same_track_title(local, remote), local
    assert not same_track_title("Skitali", "Σκοτάδι"), "other consonants"
    assert not same_track_title("Skitali", "Skytali"), "only against a Greek title"
    assert not same_track_title("Σκυτάλη", "Skitali"), "only a Latin file against a Greek release title"
    local = {"tracks": [{"title": "Skitali"}, {"title": "Ahortagho Skili"}]}
    assert "track_list" in album_signals(local, {"tracks": [{"title": "Σκυτάλη"}, {"title": "Αχόρταγο σκυλί"}]})


def test_a_contraction_agrees_with_its_words_written_out():
    from music_app.services.musicbrainz_track_order import same_track_title

    assert same_track_title("Soon You Will Be Leaving", "Soon You’ll Be Leaving")
    assert same_track_title("We Are Not Alone", "We're Not Alone")
    assert same_track_title("I Can't Stop", "I Cannot Stop") is False, "only the listed forms"
    assert not same_track_title("Soon You Will Be Leaving", "Soon You’d Be Leaving")


def test_a_suite_named_before_a_dash_and_a_prefix_every_file_shares_are_left_out_too():
    from music_app.services.musicbrainz_evidence import album_signals

    suites = [f"Book of Vela - {title}" if index < 8 else title for index, title in enumerate(TITLES)]
    remote = _release(CHOSEN)["media"][0]["tracks"]
    assert "track_list" in album_signals({"tracks": _local(titles=suites)}, {"tracks": remote})
    numbered = [f"Vela Part {numeral}" for numeral in "I II III IV V VI VII VIII IX X XI XII".split()]
    bare = _release(CHOSEN, titles="I II III IV V VI VII VIII IX X XI XII".split())
    assert "track_list" in album_signals({"tracks": _local(titles=numbered)}, {"tracks": bare["media"][0]["tracks"]})
    assert pair_tracks(_local(titles=numbered), bare)["quality"] == "order_exact"


def test_a_title_one_letter_off_counts_for_the_tracklist_only_with_its_length():
    from music_app.services.musicbrainz_evidence import album_signals

    remote = _release(CHOSEN, titles=[title.replace("e", "x", 1) for title in TITLES])["media"][0]["tracks"]
    assert "track_list" in album_signals({"tracks": _local()}, {"tracks": remote})
    later = [{**track, "duration_seconds": track["duration_seconds"] + 20} for track in _local()]
    assert "track_list" not in album_signals({"tracks": later}, {"tracks": remote})


def test_among_equally_fitting_editions_the_earliest_is_chosen():
    result, _calls, _releases = _decide(
        _local(), _release(CHOSEN), [_edition(CHOSEN, date="2007"), _edition(OTHER, date="1998"),
                                     _edition(EXACT, date="1998-07-09")], {EXACT: _release(EXACT)})
    assert result["release_mbid"] == EXACT


def test_an_edition_of_the_groups_original_year_comes_before_the_albums_title():
    result, _calls, _releases = _decide(
        _local(), _release(CHOSEN), [_edition(CHOSEN, date="2007"), _edition(SECOND, date="2004"),
                                     _edition(EXACT, date="1998-03", title="Tin Lantern Book")],
        {EXACT: _release(EXACT, title="Tin Lantern Book")}, year=2004, group_date="1998-03-01")
    assert result["release_mbid"] == EXACT


def test_an_original_year_edition_never_outranks_a_better_fit_and_without_one_the_title_decides():
    reordered = _decide(
        _local(), _release(CHOSEN), [_edition(CHOSEN, date="2007"), _edition(EXACT, date="1998", order=SWAPPED)],
        {EXACT: _release(EXACT, SWAPPED)}, group_date="1998")[0]
    assert reordered["release_mbid"] == CHOSEN
    no_original = _decide(
        _local(), _release(CHOSEN, title="Tin Lantern Book"),
        [_edition(CHOSEN, date="2004", title="Tin Lantern Book"), _edition(EXACT, date="2007")],
        {EXACT: _release(EXACT)}, group_date="1998")[0]
    assert no_original["release_mbid"] == EXACT


def test_an_original_year_edition_listing_no_lengths_never_beats_the_edition_whose_lengths_fit():
    # A first-year vinyl lists every song in order but no lengths; a later CD's lengths fit the files.
    vinyl = _edition(EXACT, date="1977-07-25")
    for track in vinyl["media"][0]["tracks"]:
        track["length"] = None
    tracklist = _release(EXACT)
    for track in tracklist["media"][0]["tracks"]:
        track["length"] = None
    result = _decide(_local(), _release(CHOSEN), [_edition(CHOSEN, date="1998"), vinyl], {EXACT: tracklist},
                     group_date="1977")[0]
    assert result["release_mbid"] == CHOSEN
    # Fitting as well, the original-year edition is the album's.
    result = _decide(_local(), _release(CHOSEN), [_edition(CHOSEN, date="1998"), _edition(EXACT, date="1977-07-25")],
                     {EXACT: _release(EXACT)}, group_date="1977")[0]
    assert result["release_mbid"] == EXACT


def test_a_pseudo_release_gives_way_to_the_original_it_translates_when_that_fits_too():
    # The pseudo-release spells the tracks in Latin; its original, in the group's first year, has
    # the same recordings and lengths and another script. An unlinked edition never stands in.
    latin = [f"Romaji {index}" for index in range(12)]
    native = [f"原題 {index}" for index in range(12)]
    result, calls, releases = _decide(
        _local(titles=latin), _release(CHOSEN, titles=latin, status="Pseudo-Release"),
        [_edition(CHOSEN, titles=latin, date=""), _edition(OTHER, titles=native, date="1988"),
         _edition(EXACT, titles=native, date="1988-05-01"), _edition(SECOND, titles=native, date="2004")],
        {EXACT: _release(EXACT, titles=native)}, group_date="1988", translates=[SECOND, EXACT])
    assert result["release_mbid"] == EXACT and EXACT in releases
    assert result["edition"]["match_quality"] == "order_exact", "paired through the pseudo-release's own titles"
    # Every length agreeing in place, the original in another script is certain on its own; the
    # pseudo-release's link is asked at most once.
    assert [call[0] for call in calls].count("lookup_release_transliteration") <= 1


def test_the_original_of_a_pseudo_release_fits_by_the_titled_pair_tolerance_of_3_percent():
    # Its recordings prove it the same; its lengths, another transfer, run 4 s longer each.
    latin = [f"Romaji {index}" for index in range(12)]
    later = _edition(EXACT, titles=latin, date="1988")
    for track in later["media"][0]["tracks"]:
        track["length"] += 4_000
    later["media"][0]["tracks"][4]["length"] += 8_000  # one track 12 s off, as the "durations" rule allows
    result = _decide(_local(titles=latin), _release(CHOSEN, titles=latin, status="Pseudo-Release"),
                     [_edition(CHOSEN, titles=latin, date=""), later], {EXACT: _release(EXACT, titles=latin)},
                     translates=[EXACT])[0]
    assert result["release_mbid"] == EXACT


def test_a_pseudo_release_stays_when_its_original_does_not_fit_and_an_official_release_never_asks():
    latin = [f"Romaji {index}" for index in range(12)]
    longer = _edition(EXACT, titles=latin, date="1988")
    for track in longer["media"][0]["tracks"]:
        track["length"] += 20_000
    kept = _decide(_local(titles=latin), _release(CHOSEN, titles=latin, status="Pseudo-Release"),
                   [_edition(CHOSEN, titles=latin, date=""), longer], {}, translates=[EXACT])[0]
    assert kept["release_mbid"] == CHOSEN
    _result, calls, _releases = _decide(_local(), _release(CHOSEN), [_edition(CHOSEN)], {}, translates=[EXACT])
    assert "lookup_release_transliteration" not in [call[0] for call in calls]


def test_without_the_earliness_step_equally_fitting_editions_keep_the_release_first_chosen(monkeypatch):
    from music_app.services import musicbrainz_release_identity

    monkeypatch.setattr(musicbrainz_release_identity, "EARLIEST_EDITION_STEP", False)
    result, _calls, _releases = _decide(
        _local(), _release(CHOSEN), [_edition(CHOSEN, date="2007"), _edition(OTHER, date="1998"),
                                     _edition(EXACT, date="1998-07-09")], {EXACT: _release(EXACT)})
    assert result["release_mbid"] == CHOSEN


def test_a_date_with_unknown_parts_ranks_by_the_parts_it_knows():
    result, _calls, _releases = _decide(
        _local(), _release(CHOSEN), [_edition(CHOSEN, date="2007"), _edition(OTHER, date="????"),
                                     _edition(EXACT, date="1998-??-09")], {EXACT: _release(EXACT)})
    assert result["release_mbid"] == EXACT


def test_a_file_named_after_a_work_pairs_with_that_works_movement_of_its_length():
    works = [f"Book of Vela: {title}" if index < 6 else f"Two Pieces: {title}" for index, title in enumerate(TITLES)]
    local = _local(titles=[*TITLES[:6], "Two Pieces", *TITLES[7:]])
    local[6]["duration_seconds"] += 5  # another transfer: beyond length alone, within 3 % of a titled pair
    assert pair_tracks(local, _release(CHOSEN, titles=works))["quality"] == "order_exact"


def test_a_long_title_two_letters_off_pairs_where_its_length_agrees():
    remote = [*TITLES[:3], "Ai Margini Della Notte", *TITLES[4:]]
    local = _local(titles=[*TITLES[:3], "Al Margini Dela Notte", *TITLES[4:]])
    local[3]["duration_seconds"] += 5
    assert pair_tracks(local, _release(CHOSEN, titles=remote))["quality"] == "order_exact"
    # A short title a letter off is another song.
    local = _local(titles=[*TITLES[:4], "No Day", *TITLES[5:]])
    local[4]["duration_seconds"] += 5
    assert pair_tracks(local, _release(CHOSEN))["unpaired"] == [4]


# Leftovers: title forms, part numbers, split and merged tracks ---------------------------------

def test_a_release_title_with_its_part_spelled_out_or_a_subtitle_is_the_same_song():
    from music_app.services.musicbrainz_track_order import same_track_title

    assert same_track_title("Overture (Part 1)", "Overture Pt. 1: Introduction")
    assert same_track_title("Vela Suite Part One", "Vela Suite, Pt. 1")
    # A cut-off title never pairs another part: "Part I" is not "Part III".
    assert not same_track_title("Long Winter Journey Through the Hills, Part I", "Long Winter Journey Through the Hills, Part III")


def test_an_exactly_titled_release_track_pairs_before_a_version_in_brackets():
    titles = [*TITLES[:10], "The Glass Pond (12 Inch Version)", "The Glass Pond"]
    local = _local(titles=[*TITLES[:10], "The Glass Pond", "The Glass Pond (12 Inch Version)"])
    for track in local[10:]:
        track["duration_seconds"] = 290
    release = _release(CHOSEN, titles=titles)
    for track in release["media"][0]["tracks"][10:]:
        track["length"] = 290_000
    paired = pair_tracks(local, release)
    assert [(item["track_number"], item["release_position"]) for item in paired["pairing"][10:]] == [(11, 12), (12, 11)]


def test_two_local_files_of_one_joined_release_track_pair_with_it_together():
    # The release joins two songs as one track ("The Glass Pond / Only for the Tide", 605 s); the
    # local files hold each (290 s, 315 s).
    titles = [*TITLES[:10], "The Glass Pond / Only for the Tide"]
    release = _release(CHOSEN, titles=titles + ["unused"])
    release["media"][0]["tracks"] = release["media"][0]["tracks"][:11]
    release["media"][0]["tracks"][10]["length"] = (290 + 315) * 1000
    paired = pair_tracks(_local(), release)
    assert paired["quality"] != "ambiguous" and paired["unpaired"] == []
    assert [(item["track_number"], item["release_position"]) for item in paired["pairing"][10:]] == [(11, 11), (12, 11)]


def test_one_local_file_of_two_release_tracks_pairs_with_the_first_and_covers_the_second():
    local = _local()[:11]
    local[10].update(title="The Glass Pond / Only for the Tide", duration_seconds=290 + 315)
    paired = pair_tracks(local, _release(CHOSEN))
    assert paired["quality"] != "ambiguous" and paired["unpaired"] == []


# The stored per-pair record ------------------------------------------------------------------

def test_every_pair_is_recorded_with_its_length_difference_and_the_release_tracks_left_without_a_file():
    local = _local()[:11]
    local[3]["duration_seconds"] = SECONDS[3] + 2
    paired = pair_tracks(local, _release(CHOSEN))
    assert paired["quality"] == "order_exact" and len(paired["pairing"]) == 11
    assert paired["pairing"][3] == {"disc_number": 1, "track_number": 4, "release_disc": 1, "release_position": 4,
                                    "length_delta_s": 2.0, "joined": False}
    assert paired["missing"] == [{"release_disc": 1, "release_position": 12}]


def test_files_of_one_joined_release_track_are_merged_and_a_joined_file_is_split():
    titles = [*TITLES[:10], "The Glass Pond / Only for the Tide"]
    release = _release(CHOSEN, titles=titles + ["unused"])
    release["media"][0]["tracks"] = release["media"][0]["tracks"][:11]
    release["media"][0]["tracks"][10]["length"] = (290 + 315 + 4) * 1000
    paired = pair_tracks(_local(), release)
    assert [(item["joined"], item["length_delta_s"]) for item in paired["pairing"][10:]] == [("merged", -4.0)] * 2
    assert paired["missing"] == []

    local = _local()[:11]
    local[10].update(title="The Glass Pond / Only for the Tide", duration_seconds=290 + 315)
    paired = pair_tracks(local, _release(CHOSEN))
    assert [(item["release_position"], item["joined"], item["length_delta_s"]) for item in paired["pairing"][10:]] \
        == [(11, "split", 0.0)]
    assert paired["missing"] == [], "the second song of the split file is covered"


# Order is judged by the release positions the files pair with, never by list places -------------

def _places(paired):
    return [(item["track_number"], item["release_disc"], item["release_position"]) for item in paired["pairing"]]


def test_a_missing_release_track_is_a_gap_and_every_later_track_is_still_in_place():
    local = [track for track in _local() if track["track_number"] != 3]
    paired = pair_tracks(local, _release(CHOSEN))
    assert (paired["quality"], paired["unpaired"]) == ("order_exact", [])
    assert paired["missing"] == [{"release_disc": 1, "release_position": 3}]
    # The negative: the same files with two of them swapped still differ in order.
    local[8], local[9] = {**local[9], "track_number": local[8]["track_number"]}, {**local[8], "track_number": local[9]["track_number"]}
    assert pair_tracks(local, _release(CHOSEN))["quality"] == "reordered"


def test_an_ordered_subset_numbered_without_the_gap_is_in_order_and_incomplete():
    local = [{**track, "track_number": number} for number, track in
             enumerate((track for track in _local() if track["track_number"] != 11), start=1)]
    paired = pair_tracks(local, _release(CHOSEN))
    assert paired["quality"] == "order_exact"
    assert paired["missing"] == [{"release_disc": 1, "release_position": 11}]
    assert _places(paired)[-1] == (11, 1, 12)


def test_one_extra_local_track_after_the_release_order_is_a_local_extra_not_a_reorder():
    local = [*_local(), {"title": "Hidden Bonus", "duration_seconds": 61, "disc_number": 1, "track_number": 13}]
    paired = pair_tracks(local, _release(CHOSEN))
    assert (paired["quality"], paired["unpaired"], paired["missing"]) == ("order_exact", [12], [])


def test_a_track_left_at_the_same_slot_as_a_release_track_is_in_order_and_unconfirmed():
    local = _local(titles=TITLES[:4] + ["Untitled Take"] + TITLES[5:])
    local[4]["duration_seconds"] = 400
    paired = pair_tracks(local, _release(CHOSEN))
    assert (paired["quality"], paired["unpaired"]) == ("order_exact", [4])
    # The release track no file confirms names the file at its slot.
    assert paired["missing"] == [{"release_disc": 1, "release_position": 5, "disc_number": 1, "track_number": 5}]
    # The negatives: two files left where one release track is, or a leftover beside a moved
    # pair, cannot be placed.
    two = [*local[:5], {"title": "Second Take", "duration_seconds": 500, "disc_number": 1, "track_number": 6},
           *[{**track, "track_number": track["track_number"] + 1} for track in local[5:]]]
    assert pair_tracks(two, _release(CHOSEN))["quality"] == "ambiguous"
    assert pair_tracks(local, _release(CHOSEN, SWAPPED))["quality"] == "ambiguous"


def test_one_disc_of_a_two_disc_release_is_in_order_with_the_other_disc_missing():
    local = [{**track, "track_number": number} for number, track in enumerate(_local()[6:], start=1)]
    paired = pair_tracks(local, _two_discs(CHOSEN))
    assert paired["quality"] == "order_exact"
    assert _places(paired) == [(number, 2, number) for number in range(1, 7)]
    assert [item["release_disc"] for item in paired["missing"]] == [1] * 6


def test_an_untagged_disc_beside_a_tagged_one_is_the_release_disc_it_matches_and_proposes_only_its_disc():
    from music_app.services.musicbrainz_track_order import track_order_proposals

    # The untagged files (release disc 2) sort before the tagged disc 1.
    local = [{**track, "disc_number": None, "track_number": number} for number, track in enumerate(_local()[6:], start=1)]
    local += [{**track, "disc_number": 1} for track in _local()[:6]]
    paired = pair_tracks(local, _two_discs(CHOSEN))
    assert paired["quality"] == "order_exact"
    assert track_order_proposals(paired["pairing"], one_disc=False, in_order=True) == [
        {"field": "disc_number", "disc_number": 0, "track_number": number, "current_value": "0", "proposed_value": "2",
         "extra": False}
        for number in range(1, 7)]
    # The negative: untagged files spread over both release discs are not one disc.
    mixed = [{**track, "disc_number": None} for track in local[:6]]
    mixed[0], mixed[1] = {**local[6], "disc_number": None, "track_number": 1}, {**local[7], "disc_number": None, "track_number": 2}
    assert pair_tracks(mixed + local[8:], _two_discs(CHOSEN))["quality"] != "order_exact"
    # A tagged album in place proposes nothing.
    assert track_order_proposals(pair_tracks(_local(), _release(CHOSEN))["pairing"], one_disc=False, in_order=True) == []


def test_files_numbered_alphabetically_by_title_say_so():
    order = sorted(range(12), key=lambda index: TITLES[index].casefold())
    local = [{**track, "track_number": number} for number, track in enumerate((_local()[index] for index in order), start=1)]
    paired = pair_tracks(local, _release(CHOSEN))
    assert (paired["quality"], paired["cause"]) == ("reordered", "alphabetical_order")
    # The negative: two swapped tracks are just another order.
    assert pair_tracks(_local(SWAPPED), _release(CHOSEN))["cause"] is None


def _titled(places):
    """The album in order, the title of each place in ``places`` taken from the place it maps to."""
    return _local(titles=[TITLES[places.get(index, index)] for index in range(12)])


def test_titles_on_the_wrong_songs_of_an_album_in_order_say_so():
    # Three titles moved round and two exchanged, every length its own place's and far from the named song's.
    paired = pair_tracks(_titled({0: 1, 1: 2, 2: 0, 4: 5, 5: 4}), _release(CHOSEN))
    assert (paired["quality"], paired["cause"]) == ("order_exact", "titles_on_wrong_files")
    assert [(item["track_number"], item["release_position"]) for item in paired["pairing"]] == [
        (number, number) for number in range(1, 13)]
    # The negatives: every title its own song's, and one song titled as another that keeps its title too.
    assert pair_tracks(_local(), _release(CHOSEN))["cause"] is None
    assert pair_tracks(_titled({4: 5}), _release(CHOSEN))["cause"] is None


def test_two_songs_of_about_equal_length_under_each_others_titles_are_never_marked_in_order():
    # 290 s and 291 s: each file fits the song its title names as well, so the lengths do not say which title is
    # wrong. The titles pair them, as another order to approve; equal lengths name no cause at all.
    release = _release(CHOSEN)
    for second in (290, 291):
        release["media"][0]["tracks"][11]["length"] = second * 1000
        local = _titled({10: 11, 11: 10})
        local[11]["duration_seconds"] = second
        paired = pair_tracks(local, release)
        assert paired["quality"] == "reordered"
        assert second == 291 or paired["cause"] is None
    # Beside them, three titles truly on the wrong songs do not mark the album in order either.
    local = _titled({0: 1, 1: 2, 2: 0, 10: 11, 11: 10})
    local[11]["duration_seconds"] = 291
    assert pair_tracks(local, release)["quality"] != "order_exact"


def test_title_tags_crossed_between_files_whose_audio_is_in_place_say_so():
    # The Glass Pond and Only for the Tide run 290 s and 296 s: each file's audio fits its own slot,
    # while its title names the other track (within a title pair's 3 %).
    release = _release(CHOSEN)
    release["media"][0]["tracks"][11]["length"] = 296_000
    local = _local(titles=TITLES[:10] + ["Only for the Tide", "The Glass Pond"])
    local[11]["duration_seconds"] = 296
    paired = pair_tracks(local, release)
    assert (paired["quality"], paired["cause"]) == ("reordered", "titles_on_wrong_files")
    # The negative: files whose audio moved with their titles are in another order.
    local = _local(SWAPPED)
    assert pair_tracks(local, _release(CHOSEN))["cause"] is None


def test_the_decision_stores_why_a_reordered_album_differs():
    order = sorted(range(12), key=lambda index: TITLES[index].casefold())
    local = [{**track, "track_number": number} for number, track in enumerate((_local()[index] for index in order), start=1)]
    result, _calls, _releases = _decide(local, _release(CHOSEN), [_edition(CHOSEN)], {})
    assert (result["edition"]["match_quality"], result["edition"]["track_order_cause"]) == ("reordered", "alphabetical_order")
    result, _calls, _releases = _decide(_local(), _release(CHOSEN), [_edition(CHOSEN)], {})
    assert result["edition"]["track_order_cause"] is None


def test_a_song_on_two_discs_pairs_with_the_copy_at_its_own_place_before_a_closer_length():
    # Disc 2 repeats "The Anvil Song" a second closer to the file's length; disc 1 holds it at track 6.
    release = _two_discs(CHOSEN)
    release["media"][1]["tracks"].append({"position": 7, "title": "The Anvil Song", "length": (SECONDS[5] + 1) * 1000,
                                          "artist_credit": []})
    local = [{**track, "duration_seconds": track["duration_seconds"] + (1 if index == 5 else 0)}
             for index, track in enumerate(_local())]
    local = [{**track, "disc_number": 1 if track["track_number"] <= 6 else 2,
              "track_number": (track["track_number"] - 1) % 6 + 1} for track in local]
    paired = pair_tracks(local, release)
    assert (paired["quality"], _places(paired)[5]) == ("order_exact", (6, 1, 6))


def _side_by_side(*songs):
    """Files and a release of one disc, song by song: the file's title and seconds, the release's title and seconds."""
    local = [{"title": song[0], "duration_seconds": song[1], "disc_number": 1, "track_number": number}
             for number, song in enumerate(songs, start=1)]
    return pair_tracks(local, {"media": [{"position": 1, "tracks": [
        {"position": number, "title": song[-2], "length": song[-1] * 1000} for number, song in enumerate(songs, start=1)]}]})


def _longer(titles, seconds, by):
    """An album titled as its release, whose songs are ``by`` seconds longer."""
    return [(title, length + more, title, length) for title, length, more in zip(titles, seconds, by, strict=True)]


SEA_SONGS = ["Seventh Tide", "Oar Song", "Child of Salt", "Bell Rope", "Mooring", "Gale", "Kelp", "Fair Weather", "Anchor",
             "Paper Boat", "Low Lamp"]
# "Child of Salt" is as long as the release's "Seventh Tide".
AS_LONG_AS_THE_FIRST = _longer(SEA_SONGS, [212, 230, 205, 173, 219, 240, 262, 197, 331, 155, 281],
                               [9, 22, 10, 8, 17, 8, 5, 12, 5, 5, 20])
# Every title stands at its own place, and a length fits another song better.
IN_THEIR_PLACES = {
    "titles said twice, every song longer": _longer(
        ["Tin Overture", "Crossing", "Low Lamp", "Weathervane", "Paper Boat", "Last Orders", "Low Lamp (instrumental)",
         "Crossing", "Low Lamp", "Weathervane", "Paper Boat", "Last Orders", "Tin Finale"],
        [94, 278, 181, 257, 155, 197, 257, 285, 181, 257, 155, 198, 89], [2, 9, 6, 12, 8, 9, 10, 8, 6, 11, 8, 8, 6]),
    "one title said twice, some songs longer": _longer(
        ["Sonnet", "Oar Song", "Mooring", "Gale", "La La", "Harvest", "Kelp", "Anchor", "Sonnet"],
        [245, 230, 212, 301, 190, 270, 221, 331, 253], [8, -3, 2, 9, 10, 18, -5, 4, 0]),
    "a song as long as one before it": AS_LONG_AS_THE_FIRST,
    "a song as long as one well before it": _longer(
        SEA_SONGS[:10], [300, 240, 184, 260, 332, 205, 221, 177, 273, 190], [5, 10, 7, 9, 2, 9, 10, 10, 12, 13]),
    "a song and its demo": [
        ("Lantern", 180, "Lantern", 180), ("(Call In) The Ferry", 217, "(Call In) The Ferry", 227),
        ("Gale", 240, "Gale", 240), ("(Call In) The Ferry (Demo)", 213, "(Call In) The Ferry (demo)", 213)],
    "two songs in one file and each again by itself": [
        ("Mooring", 200, "Mooring", 200), ("The Weld / A Good Tide", 337, "The Weld / A Good Tide", 337),
        ("Gale", 240, "Gale", 240), ("The Weld [Film Version]", 196, "The Weld (film version)", 196),
        ("A Good Tide [Discrete]", 147, "A Good Tide (discrete)", 147)],
}


@pytest.mark.parametrize("songs", IN_THEIR_PLACES.values(), ids=IN_THEIR_PLACES)
def test_songs_titled_as_the_release_at_their_own_places_are_those_songs(songs):
    paired = _side_by_side(*songs)
    assert [(number, position) for number, _disc, position in _places(paired)] == [
        (number, number) for number in range(1, len(songs) + 1)]
    assert (paired["quality"], paired["missing"], paired["unpaired"]) == ("order_exact", [], [])


@pytest.mark.parametrize("changed", [
    # The lengths of two songs exchanged: their names are on the wrong files.
    {9: ("Paper Boat", 281, "Paper Boat", 255), 10: ("Low Lamp", 255, "Low Lamp", 281)},
    # One title is not the release's at its place.
    {3: ("Harbour Dog", 181, "Bell Rope", 173)},
    # One length more than 30 s off.
    {1: ("Oar Song", 262, "Oar Song", 230)}], ids=["exchanged", "another title", "more than 30 s"])
def test_songs_are_not_put_in_their_places_where_a_title_or_a_length_speaks_against_it(changed):
    paired = _side_by_side(*(changed.get(index, song) for index, song in enumerate(AS_LONG_AS_THE_FIRST)))
    assert (3, 1, 1) in _places(paired) and paired["unpaired"], "paired by length, as before"


def test_of_editions_in_the_files_order_the_one_whose_numbers_are_the_files_own_wins():
    # The first chosen edition opens with an intro no file holds, so every track sits one place on.
    def with_intro(release):
        tracks = release["media"][0]["tracks"]
        release["media"][0]["tracks"] = [{"position": 1, "title": "Intro", "length": 60_000, "recording_id": "intro"},
                                         *[{**track, "position": track["position"] + 1} for track in tracks]]
        release["media"][0]["track_count"] = 13
        return release

    chosen = with_intro(_release(CHOSEN))
    result, _calls, _releases = _decide(_local(), chosen, [with_intro(_edition(CHOSEN)), _edition(EXACT, date="2005")],
                                        {EXACT: _release(EXACT)})
    assert (result["release_mbid"], result["edition"]["match_quality"]) == (EXACT, "order_exact")
    # The negative: with no edition in place, the first chosen stays, in order with a gap.
    result, _calls, _releases = _decide(_local(), chosen, [with_intro(_edition(CHOSEN))], {})
    assert (result["release_mbid"], result["edition"]["unpaired_release_positions"]) == (
        CHOSEN, [{"release_disc": 1, "release_position": 1}])


def _with_extra(local):
    return [*local, {"title": "Hidden Extra", "duration_seconds": 61, "disc_number": 1,
                     "track_number": len(local) + 1}]


def _another_at_six(local):
    return [{**track, "title": "Another Song", "duration_seconds": 100} if track["track_number"] == 6 else track
            for track in local]


@pytest.mark.parametrize(("local", "unmatched"), [
    # Files lack two of the edition's tracks and hold one it lacks after its own, in order and in
    # length: the edition, its gaps missing tracks and the file a local extra (matcher 12).
    (_with_extra(_local(range(10))), False),
    # The file it lacks among its own: the best fit, marked.
    ([*_local(range(5)), {"title": "Hidden Extra", "duration_seconds": 61, "disc_number": 1, "track_number": 6},
      *[{**track, "track_number": track["track_number"] + 1} for track in _local(range(5, 10))]], True),
    # A lacking track's place holds a file of another length, and another track is lacking.
    (_another_at_six(_local(range(11))), True),
    # Only lacking tracks, only an extra file, or a renamed file at a lacking track's own place
    # (even of another length, with nothing else lacking): an edition.
    (_local(range(10)), False), (_with_extra(_local()), False),
    (_local(titles=[*TITLES[:5], "Renamed Here", *TITLES[6:]]), False),
    (_another_at_six(_local()), False),
])
def test_files_that_lack_edition_tracks_and_hold_others_keep_the_best_fit_marked_as_no_matching_edition(
        local, unmatched):
    result, _calls, _releases = _decide(local, _release(CHOSEN), [_edition(CHOSEN)], {})
    assert result["release_mbid"] == CHOSEN
    assert result["edition"]["no_matching_edition"] is unmatched


def test_a_medley_track_pairs_one_of_its_parts_or_its_parts_run_together():
    # A soundtrack lists a medley's cues with slashes; the files name one cue, a run of them,
    # or all of them without the slashes and with a few typos.
    from music_app.services.musicbrainz_track_order import same_track_title

    medley = "A Visitor / Caught in a Net / Old Tom / Feed the Geese / Supper Is Served"
    assert same_track_title("Harbour Lights", "Opening Theme / Harbour Lights")
    assert same_track_title("A Visitor Cought In A Net Oldtom Feed The Geese Super is Served", medley)
    assert same_track_title("Rescue At Dawn / Finale", "Locked in the Tower / Rescue at Dawn / Finale")
    assert same_track_title("I'm In The Midle Of Nowhere", "I’m in the Middle of Nowhere (demo recording)")
    assert not same_track_title("Harbour", "Opening Theme / Harbour Lights")
    assert not same_track_title("Old Tom", medley)
    assert not same_track_title("Feed the Geese Supper", "Opening Theme / Harbour Lights")
