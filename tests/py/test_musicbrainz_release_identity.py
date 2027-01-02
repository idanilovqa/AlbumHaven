"""Delivery 2 release identity: one test per rule, each with its negative case.

Main-album end, display track artists for unreadable tags, release decisions on matcher-5 evidence and the resulting type. The resolver is
replayed against a fake mirror built from the shared test-mirror helpers.
"""
from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from music_app.services.musicbrainz_client import MusicBrainzClient
from music_app.services.musicbrainz_release_identity import (
    display_track_artists,
    local_discs,
    main_disc_count,
    resolve_album_releases,
)
from tests.py.musicbrainz_test_mirror import OK, group_id, release_groups_payload

ARTIST = "0383dadf-2a4e-4d10-a46a-e9e041da8eb3"


def _tracks(prefix: str, count: int, *, seconds: int = 200) -> list[dict[str, object]]:
    return [{"title": f"{prefix} {number}", "duration_seconds": seconds} for number in range(1, count + 1)]


def _medium(tracks: list[dict[str, object]], *, title: str | None = None, position: int = 1) -> dict[str, object]:
    return {"position": position, "title": title, "track_count": len(tracks),
            "tracks": [{"position": index, "title": track["title"], "length": track["duration_seconds"] * 1000}
                       for index, track in enumerate(tracks, start=1)]}


DISC_1, DISC_2, DISC_3 = _tracks("Main", 9), _tracks("Second", 8), _tracks("Extra", 6)


# Main-album end -------------------------------------------------------------------------

def test_an_unnamed_bonus_disc_becomes_bonus_from_the_original_release():
    original = {"media": [_medium(DISC_1)]}
    deluxe = {"media": [_medium(DISC_1), _medium(DISC_2, position=2)]}
    assert main_disc_count([DISC_1, DISC_2], original=original, matched=deluxe) == {
        "main_disc_count": 1, "source": "original_release"}


def test_a_named_bonus_disc_the_original_album_contains_stays_main():
    original = {"media": [_medium(DISC_1), _medium(DISC_2, title="Bonus", position=2)]}
    assert main_disc_count([DISC_1, DISC_2], original=original, matched=original) == {
        "main_disc_count": 2, "source": "original_release"}


def test_a_two_disc_original_plus_a_third_bonus_disc():
    original = {"media": [_medium(DISC_1), _medium(DISC_2, position=2)]}
    assert main_disc_count([DISC_1, DISC_2, DISC_3], original=original, matched=None)["main_disc_count"] == 2


# The main album is as many discs as the release group's smallest version.

def test_a_one_disc_version_makes_every_later_disc_a_bonus_disc():
    assert main_disc_count([DISC_1, DISC_2], original=None, matched=None, fewest_discs=1) == {
        "main_disc_count": 1, "source": "fewest_discs"}


def test_when_every_version_has_two_discs_both_are_the_main_album():
    assert main_disc_count([DISC_1, DISC_2], original=None, matched=None, fewest_discs=2) == {
        "main_disc_count": 2, "source": "fewest_discs"}


def test_a_third_local_disc_beyond_every_two_disc_version_is_a_bonus_disc():
    assert main_disc_count([DISC_1, DISC_2, DISC_3], original=None, matched=None, fewest_discs=2)[
        "main_disc_count"] == 2


def test_the_fewest_discs_rule_wins_over_the_original_release_and_medium_titles():
    # The original release is the two-disc deluxe, yet a one-disc version exists.
    original = {"media": [_medium(DISC_1), _medium(DISC_2, position=2)]}
    assert main_disc_count([DISC_1, DISC_2], original=original, matched=original, fewest_discs=1)[
        "main_disc_count"] == 1


def test_unknown_disc_counts_keep_the_earlier_evidence():
    original = {"media": [_medium(DISC_1)]}
    deluxe = {"media": [_medium(DISC_1), _medium(DISC_2, position=2)]}
    assert main_disc_count([DISC_1, DISC_2], original=original, matched=deluxe, fewest_discs=None)[
        "source"] == "original_release"


def test_the_original_release_browse_names_the_fewest_audio_discs():
    def get_json(url, _agent):
        assert "inc=media" in url
        return {"releases": [
            {"id": "11111111-1111-4111-8111-111111111111", "status": "Official", "date": "1995",
             "media": [{"format": "CD", "track-count": 8}]},
            {"id": "22222222-2222-4222-8222-222222222222", "status": "Official", "date": "2002",
             "media": [{"format": "CD", "track-count": 13}, {"format": "DVD-Video", "track-count": 4}]},
        ]}, OK
    client = MusicBrainzClient(base_url="http://127.0.0.1:5050/ws/2", user_agent="Test", get_json=get_json)
    found = client.original_release_id("33333333-3333-4333-8333-333333333333")
    assert (found["release_id"], found["fewest_discs"]) == ("11111111-1111-4111-8111-111111111111", 1)


def test_a_browse_without_media_names_no_disc_count():
    def get_json(_url, _agent):
        return {"releases": [{"id": "11111111-1111-4111-8111-111111111111", "status": "Official"}]}, OK
    client = MusicBrainzClient(base_url="http://127.0.0.1:5050/ws/2", user_agent="Test", get_json=get_json)
    assert client.original_release_id("33333333-3333-4333-8333-333333333333")["fewest_discs"] is None


def test_a_single_disc_is_the_main_album():
    assert main_disc_count([DISC_1], original=None, matched=None) == {"main_disc_count": 1, "source": "single_disc"}


def test_no_match_keeps_the_local_guess():
    assert main_disc_count([DISC_1, DISC_2], original=None, matched=None) is None


def test_an_ambiguous_match_keeps_the_local_guess():
    # The original's single disc is another arrangement: its tracks agree with no local disc.
    original = {"media": [_medium(_tracks("Other", 12))]}
    matched = {"media": [_medium(DISC_1), _medium(DISC_2, position=2)]}
    assert main_disc_count([DISC_1, DISC_2], original=original, matched=matched) is None


def test_medium_titles_on_the_matched_release_decide_without_an_original():
    matched = {"media": [_medium(DISC_1), _medium(DISC_2, position=2, title="Bonus Disc")]}
    assert main_disc_count([DISC_1, DISC_2], original=None, matched=matched) == {
        "main_disc_count": 1, "source": "medium_titles"}


def test_a_bonus_title_before_a_main_disc_is_no_answer():
    matched = {"media": [_medium(DISC_1, title="Bonus"), _medium(DISC_2, position=2)]}
    assert main_disc_count([DISC_1, DISC_2], original=None, matched=matched) is None


def test_local_discs_group_by_disc_number_in_track_order():
    tracks = [{"title": "b", "disc_number": 2, "track_number": 1}, {"title": "a2", "disc_number": 1, "track_number": 2},
              {"title": "a1", "disc_number": 1, "track_number": 1}]
    assert [[track["title"] for track in disc] for disc in local_discs(tracks)] == [["a1", "a2"], ["b"]]


def test_an_untagged_track_beside_tagged_discs_is_never_folded_into_disc_1():
    tracks = [{"title": "b", "disc_number": 2, "track_number": 1}, {"title": "a1", "disc_number": 1, "track_number": 1},
              {"title": "x1", "disc_number": None, "track_number": 1}]
    assert [[track["title"] for track in disc] for disc in local_discs(tracks)] == [["a1"], ["b"], ["x1"]]


# Display track artists --------------------------------------------------------------------

TENMON = "c6f1bd77-2a0f-4f33-a4d6-b1c9c43b3a3e"
RELEASE = {"media": [{"position": 1, "tracks": [
    {"position": 1, "title": "Opening", "artist_credit": [
        {"name": "天門", "artist_mbid": TENMON, "artist_name": "天門", "join_phrase": ""}]},
    {"position": 2, "title": "Closing", "artist_credit": [
        {"name": "Alden Marsh", "artist_mbid": ARTIST, "artist_name": "Alden Marsh", "join_phrase": " & "},
        {"name": "Howard Ashby", "artist_mbid": TENMON, "artist_name": "Howard Ashby", "join_phrase": ""}]},
]}]}


def test_an_unreadable_track_artist_shows_the_matched_release_credit():
    shown = display_track_artists([{"title": "Opening", "artist": "??", "disc_number": 1, "track_number": 1},
                                   {"title": "Closing", "artist": "", "disc_number": 1, "track_number": 2}], RELEASE)
    assert [(item["track_number"], item["artist"]) for item in shown] == [
        (1, "天門"), (2, "Alden Marsh & Howard Ashby")]


def test_a_readable_track_artist_or_another_title_is_never_replaced():
    assert display_track_artists([{"title": "Opening", "artist": "Someone", "disc_number": 1, "track_number": 1},
                                  {"title": "Not Closing", "artist": "??", "disc_number": 1, "track_number": 2}],
                                 RELEASE) == []


# Release decisions on album evidence ------------------------------------------------------

TRACKS = [("Opening", 200), ("Middle", 250), ("Closing", 300)]
RELEASE_ID = "8c290dbc-d78d-32a3-8067-ea418cbcc72d"


def _album(title: str, tracks=TRACKS, album_id: int = 1) -> dict[str, object]:
    return {"id": album_id, "title": title, "year": 2000,
            "tracks": [{"title": name, "duration_seconds": seconds, "disc_number": 1, "track_number": number,
                        "artist": "??" if number == 1 else "Artist"}
                       for number, (name, seconds) in enumerate(tracks, start=1)]}


def _client(*, remote_tracks=TRACKS, group_genres=(("power metal", 2),), titles=("Ashen Wings",), deluxe=None):
    """``deluxe``: the id of a second edition of the group, titled "Ashen Wings (Deluxe Edition)" and listed first."""
    def name_of(release_id):
        return f"{titles[0]} (Deluxe Edition)" if release_id == deluxe else titles[0]

    def get_json(url, _agent, **_kwargs):
        parsed = urlparse(url)
        query = parse_qs(parsed.query)
        if parsed.path.endswith("/release-group") and "artist" in query:
            return release_groups_payload(ARTIST, list(titles)), OK
        if parsed.path.endswith("/release") and "artist" in query:
            return {"release-count": 0, "releases": []}, OK
        if "/release-group/" in parsed.path:
            return {"id": parsed.path.rsplit("/", 1)[-1], "title": titles[0], "primary-type": "Album",
                    "secondary-types": ["Live"], "first-release-date": "2000",
                    "genres": [{"name": name, "count": count} for name, count in group_genres]}, OK
        if parsed.path.endswith("/release") and "release-group" in query:
            return {"releases": [{"id": listed, "title": name_of(listed), "date": "2000", "status": "Official",
                                  "media": [{"track-count": len(remote_tracks), "tracks": [
                                      {"title": name, "length": seconds * 1000}
                                      for name, seconds in remote_tracks]}]}
                                 for listed in filter(None, (deluxe, RELEASE_ID))]}, OK
        if "/release/" in parsed.path:
            asked = parsed.path.rsplit("/", 1)[-1]
            return {"id": asked, "title": name_of(asked), "date": "2000", "barcode": "731452340221",
                    "release-group": {"id": group_id(ARTIST, titles[0])},
                    "artist-credit": [{"name": "Varrow", "joinphrase": "", "artist": {"id": ARTIST, "name": "Varrow"}}],
                    "media": [{"position": 1, "track-count": len(remote_tracks), "tracks": [
                        {"position": number, "title": name, "length": seconds * 1000,
                         "artist-credit": [{"name": "Varrow", "joinphrase": "", "artist": {"id": ARTIST, "name": "Varrow"}}]}
                        for number, (name, seconds) in enumerate(remote_tracks, start=1)]}]}, OK
        if parsed.path.endswith("/recording/"):
            return {"count": 0, "recordings": []}, OK
        if parsed.path.endswith("/release-group/"):
            return {"release-groups": []}, OK
        raise AssertionError(f"unexpected request {url}")

    return MusicBrainzClient(base_url="http://127.0.0.1:5050/ws/2", user_agent="Test", get_json=get_json)


def _resolve(album, **client_options):
    return resolve_album_releases({"artist_mbid": ARTIST, "canonical_name": "Varrow", "local_name": "Varrow",
                                   "albums": [album]}, client=_client(**client_options))


def test_title_tracks_and_count_make_a_certain_release_with_its_group_data():
    outcome = _resolve(_album("Ashen Wings"))
    [album] = outcome["albums"]
    assert album["state"] == "release" and album["release_mbid"] == RELEASE_ID
    assert album["release_group_mbid"] == group_id(ARTIST, "Ashen Wings")
    group = outcome["release_groups"][album["release_group_mbid"]]
    assert (group["primary_type"], group["secondary_types"], group["genres"][0]["name"]) == (
        "Album", ["Live"], "power metal")
    assert outcome["releases"][RELEASE_ID]["barcode"] == "731452340221"
    assert album["track_artists"] == [{"disc_number": 1, "track_number": 1, "artist": "Varrow",
                                       "artist_mbids": [ARTIST]}]
    assert album["main_disc"] == {"main_disc_count": 1, "source": "single_disc"}


def test_an_edition_moved_from_the_title_to_its_tag_finds_the_same_release_again():
    deluxe = "8c290dbc-d78d-32a3-8067-ea418cbcc7de"
    for album, release in (
            (_album("Ashen Wings (Deluxe Edition)"), deluxe), ({**_album("Ashen Wings"), "edition": "Deluxe Edition"}, deluxe),
            (_album("Ashen Wings"), RELEASE_ID), ({**_album("Ashen Wings"), "edition": "Japan"}, RELEASE_ID)):
        [found] = _resolve(album, deluxe=deluxe)["albums"]
        assert (found["state"], found["release_mbid"]) == ("release", release)


def test_a_same_titled_release_with_other_tracks_stays_unresolved():
    outcome = _resolve(_album("Ashen Wings"), remote_tracks=[("Else", 100), ("Other", 400), ("Third", 90)])
    [album] = outcome["albums"]
    assert (album["state"], album["diagnostic"], album["release_group_mbid"]) == ("unresolved", "tracks_differ", None)
    assert outcome["release_groups"] == {} and outcome["releases"] == {}


def test_an_album_no_release_is_titled_like_stays_unresolved_with_its_reason():
    outcome = _resolve(_album("Sacred Shore"))
    assert [(album["state"], album["diagnostic"]) for album in outcome["albums"]] == [("unresolved", "no_title_match")]


def test_a_spent_budget_is_retried_never_stored_as_absent(monkeypatch):
    from music_app.services import musicbrainz_release_identity as module
    monkeypatch.setattr(module, "_BASE_REQUESTS", 0)
    monkeypatch.setattr(module, "_REQUESTS_PER_ALBUM", 0)
    outcome = _resolve(_album("Ashen Wings"))
    assert [album["diagnostic"] for album in outcome["albums"]] == ["budget_exhausted"]


def test_an_album_the_artist_matcher_left_without_tracks_still_gets_them_compared(monkeypatch):
    # Matcher 5 stops at "strong" (year and count) without fetching tracks; a release
    # needs them, so the release pass fetches them itself.
    from music_app.services import musicbrainz_release_identity as module
    monkeypatch.setattr(module, "_compare_tracks", lambda *args, **kwargs: None)
    [album] = _resolve(_album("Ashen Wings"))["albums"]
    assert (album["state"], album["release_mbid"]) == ("release", RELEASE_ID)


def test_without_a_tracklist_to_compare_an_album_is_only_a_release_group():
    # MusicBrainz lists the release but not its tracks: the title and year agree, nothing
    # proves which release it is.
    [album] = _resolve(_album("Ashen Wings"), remote_tracks=[])["albums"]
    assert (album["state"], album["release_mbid"], album["diagnostic"]) == ("release_group", None, None)


# Replayed from recorded mirror answers.
# MusicBrainz lists a data track first, the tags are cut at ID3v1's 30 characters and
# write "Main Theme" where MusicBrainz writes "MainTheme".

_FIXTURE = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "musicbrainz"
                        / "delivery-2-release-identity-mirror.json").read_text(encoding="utf-8"))


def _replay_client():
    def get_json(url, _agent, **_kwargs):
        parsed = urlparse(url)
        key = parsed.path.replace("/ws/2", "") + "?" + parsed.query
        assert key in _FIXTURE["responses"], f"unrecorded mirror request {key}"
        return _FIXTURE["responses"][key], OK

    return MusicBrainzClient(base_url="http://127.0.0.1:5050/ws/2", user_agent="Test", get_json=get_json)


def test_she_and_her_cat_is_its_mixed_mode_release_with_its_track_artists():
    [case] = _FIXTURE["cases"]
    outcome = resolve_album_releases(case["context"], client=_replay_client())
    [album] = outcome["albums"]
    assert (album["state"], album["release_mbid"]) == ("release", "dc94c5b7-640a-4344-a5b2-a7041f31034e")
    release = outcome["releases"][album["release_mbid"]]
    assert [track["title"] for track in release["media"][0]["tracks"]][:1] == ["MainTheme"]  # no data track
    # The preview, a tag cut short, pairs in order by its length (69 s, 70 s).
    assert [item["track_number"] for item in album["track_artists"]] == [1, 2, 3, 4, 5, 6]
    assert {item["artist"] for item in album["track_artists"]} == {"天門"}


def test_spacing_differences_in_track_titles_agree_and_other_words_do_not():
    from music_app.services.musicbrainz_evidence import album_signals
    local = {"tracks": [{"title": "Main Theme", "duration_seconds": 0}, {"title": "Ending Theme", "duration_seconds": 0}]}
    assert "track_list" in album_signals(local, {"tracks": [{"title": "MainTheme"}, {"title": "EndingTheme"}]})
    assert "track_list" not in album_signals(local, {"tracks": [{"title": "Maintenance"}, {"title": "Endings"}]})


def test_a_tag_cut_at_thirty_characters_agrees_with_the_title_it_starts_and_a_short_one_does_not():
    from music_app.services.musicbrainz_evidence import _starts_remote_title
    assert _starts_remote_title("Main Theme (Memory of Prize ve", {"mainthemememoryofprizeversion"})
    assert not _starts_remote_title("Main Theme", {"mainthemememoryofprizeversion"})
    assert not _starts_remote_title("Main Theme (Memory of Prize ve", {"mainthemememoryofprizeve"})


def test_data_tracks_are_dropped_and_audio_tracks_kept():
    from music_app.services.musicbrainz_client import _audio_tracks
    data = {"title": "[data track]", "artist-credit": [
        {"artist": {"id": "33cf029c-63b0-41a0-9855-be2a3665fb3b", "name": "[data]"}}]}
    assert _audio_tracks({"tracks": [data, {"title": "Data"}, {"title": "Song"}]}) == [{"title": "Data"}, {"title": "Song"}]


def test_only_a_mixed_mode_disc_may_hold_one_more_track_than_the_rip():
    from music_app.services.musicbrainz_enrichment import _audio_track_count_may_be
    assert _audio_track_count_may_be({"discs": [{"track_count": 7, "format": "Mixed Mode CD"}]}, 6)
    assert _audio_track_count_may_be({"discs": [{"track_count": 7, "format": "Mixed Mode CD"}]}, 7)
    assert not _audio_track_count_may_be({"discs": [{"track_count": 7, "format": "CD"}]}, 6)


# Release type in album details: "Live", not "Album • Live".
def test_an_album_with_secondary_types_shows_only_the_secondary_types():
    from music_app.services.musicbrainz_release_identity import release_type_label
    assert release_type_label("Album", ["Live"]) == "Live"
    assert release_type_label("Album", ["Compilation"]) == "Compilation"
    assert release_type_label("album", ["Demo"]) == "Demo"
    assert release_type_label("Album", ["Soundtrack", "Live"]) == "Soundtrack • Live"


def test_a_plain_album_shows_album():
    from music_app.services.musicbrainz_release_identity import release_type_label
    assert release_type_label("Album", []) == "Album"
    assert release_type_label("Album", None) == "Album"


def test_a_primary_type_other_than_album_stays_first():
    from music_app.services.musicbrainz_release_identity import release_type_label
    assert release_type_label("EP", ["Live"]) == "EP • Live"
    assert release_type_label("Single", []) == "Single"
    assert release_type_label("Other", ["Soundtrack"]) == "Other • Soundtrack"


def test_secondary_types_without_a_primary_type_show_alone():
    from music_app.services.musicbrainz_release_identity import release_type_label
    assert release_type_label(None, ["Compilation"]) == "Compilation"


def test_without_musicbrainz_types_the_local_tag_keeps_the_type():
    from music_app.services.musicbrainz_release_identity import release_type_label
    assert release_type_label(None, []) is None
    assert release_type_label("", ["", "  "]) is None
    assert release_type_label(None, "Live") is None, "a malformed stored value is not a type list"


@pytest.mark.parametrize(("album_derived", "track_derived", "flagged"), [
    ([], [], False), (["title"], [], True), ([], ["title"], True), (["year"], ["artist"], True)])
def test_a_decision_reached_through_file_names_is_flagged_so_it_never_promotes_the_artist(
        album_derived, track_derived, flagged):
    from music_app.services.musicbrainz_release_identity import _decision

    album = {"id": 1, "title": "Cedar", "year": 1993, "derived": album_derived,
             "tracks": [{"title": "Song", "derived": track_derived}, {"title": "Other Song"}]}
    evidence = {"title": "exact", "group": {"id": "g"}, "signals": {"track_list", "track_count"},
                "level": "strong", "release_id": "r", "disc": None}

    result = _decision(album, evidence)

    assert result["state"] == "release"
    assert ("file_names" in result["signals"]) is flagged


# A partial title, and evidence never given up -----------------------------------------------

def test_a_partial_title_the_per_artist_tracklist_cap_skipped_is_compared_before_the_decision(monkeypatch):
    # The artist's first albums used up the comparisons: an album whose release group only
    # contains its title has no level until its tracks are compared, and is still compared.
    from music_app.services import musicbrainz_enrichment
    monkeypatch.setattr(musicbrainz_enrichment, "_MAX_TRACKLISTS_PER_CANDIDATE", 0)
    [album] = _resolve(_album("The Lantern Keeper"), titles=("Varrow's New Production of the Lantern Keeper",))["albums"]
    assert (album["state"], album["release_mbid"], album["diagnostic"]) == ("release", RELEASE_ID, None)
    assert {"track_list", "durations"} <= set(album["signals"])


def _evidence(title, group, signals, *, disc=None, alternatives=()):
    from music_app.services.musicbrainz_evidence import album_level
    return {"title": title, "group": {"id": group, "title": group, "first_release_date": "2000"},
            "remote": {"first_release_date": "2000"}, "signals": set(signals), "level": album_level(title, set(signals)),
            "release_id": None, "disc": disc, "alternatives": list(alternatives)}


def test_matching_tracks_are_never_given_up_for_a_near_title_alone():
    from music_app.services.musicbrainz_enrichment import _better_than
    # The whole set, its disc 2 compared track by track, against disc 1 titled closer.
    whole_set = _evidence("partial", "set", {"track_list", "durations", "year"})
    first_disc = _evidence("fuzzy", "set", {"track_count", "year"}, disc=1)
    assert (whole_set["level"], first_disc["level"]) == ("strong", "strong")
    assert _better_than(first_disc, whole_set) is False
    # An exact title still wins (the exact-title rule), and so does a disc whose
    # own tracks match as well.
    assert _better_than(_evidence("exact", "set", {"track_count", "year"}, disc=7), whole_set) is True
    assert _better_than(_evidence("fuzzy", "set", {"track_list", "durations", "track_count"}, disc=1), whole_set) is True


def test_a_release_title_match_keeps_the_groups_it_replaces_next_in_line():
    from music_app.services.musicbrainz_enrichment import _match_release_titles
    # Not yet compared (the cap): the best group title is only partial, so a release whose own
    # title agrees replaces it; if that release's tracks differ, the groups come next.
    best = _evidence("partial", "single", {"year"}, alternatives=[
        ({"id": "first part", "title": "first part"}, "partial"), ({"id": "second part", "title": "second part"}, "partial")])
    candidate = {"albums": [best], "release_browse": [
        {"id": "r-live", "title": "Lantern Keeper Live", "release_group_id": "live", "date": "2000", "discs": []}]}
    _match_release_titles(candidate, [_album("Lantern Keeper Live (Recorded at Home)")], ("Varrow",), mirror=None)
    [evidence] = candidate["albums"]
    assert evidence["group"]["id"] == "live"
    assert [group["id"] for group, _title in evidence["alternatives"]] == ["single", "first part", "second part"]


def test_a_group_found_by_a_reissues_title_keeps_the_groups_own_year():
    """A self-titled debut whose group is named after its hit single is found by its releases' own
    title, first by a reissue of another decade: the group, and every group in line after it, is
    dated by its own first release, so the album's year still agrees with it."""
    from music_app.services.musicbrainz_enrichment import _match_release_titles

    best = _evidence("partial", "best-of", {"durations"})
    reissue = {"id": "r-1986", "title": "Harbour Lights", "date": "1986", "release_group_id": "debut",
               "release_group_first_release_date": "1967-09-01", "discs": []}
    original = {**reissue, "id": "r-1967", "date": "1967"}
    elsewhere = {"id": "r-live", "title": "Harbour Lights", "date": "1990", "release_group_id": "live",
                 "release_group_first_release_date": "1985", "discs": []}
    candidate = {"albums": [best], "release_browse": [reissue, original, elsewhere]}
    album = {**_album("Harbour Lights"), "year": 1967}
    _match_release_titles(candidate, [album], ("Varrow",), mirror=None)
    [evidence] = candidate["albums"]
    groups = [evidence["group"], *(group for group, _title in evidence["alternatives"])]
    assert {group["id"]: group["first_release_date"] for group in groups} == {
        "debut": "1967-09-01", "live": "1985", "best-of": "2000"}
    assert "year" in evidence["signals"]


def test_a_partial_or_near_title_decides_an_album_only_with_strong_evidence():
    # A wrong match is worse than none: a compilation whose title only contains the album's,
    # agreeing on its tracklist alone (another year, another count), decides nothing.
    from music_app.services.musicbrainz_release_identity import _decision

    album = {"id": 1, "title": "Someday at Dawn", "year": 1961}
    for title in ("partial", "typo", "fuzzy"):
        one_signal = _evidence(title, "compilation", {"track_list"})
        assert one_signal["level"] == "agree"
        assert (_decision(album, one_signal)["state"], _decision(album, one_signal)["diagnostic"]) == (
            "unresolved", "title_only"), title
        strong = _evidence(title, "album", {"track_list", "durations", "year"})
        assert _decision(album, strong)["state"] == "release_group", title
    # An exact title still decides on one signal.
    assert _decision(album, _evidence("exact", "album", {"year"}))["state"] == "release_group"


def test_a_partial_title_decides_on_any_two_signals_without_its_tracklist():
    from music_app.services.musicbrainz_release_identity import _decision

    album = {"id": 1, "title": "Lantern Opera", "year": 1971}
    for title in ("partial", "typo"):
        lengths = _evidence(title, "complete lantern opera", {"durations", "track_count"})
        assert lengths["level"] is None, "the shared level still asks for the tracklist"
        assert _decision(album, lengths)["state"] == "release_group", title
        assert _decision(album, _evidence(title, "lantern opera", {"track_count"}))["state"] == "unresolved", title
        differs = _evidence(title, "lantern opera", {"durations", "track_count", "tracks_differ"})
        assert _decision(album, differs)["state"] == "unresolved", title


def test_a_compilation_or_soundtrack_only_containing_the_title_needs_matching_durations():
    from music_app.services.musicbrainz_release_identity import _decision

    album = {"id": 1, "title": "Lantern Opera", "year": 1971}
    for kind in ("Compilation", "Soundtrack"):
        def candidate(signals, title="partial"):
            evidence = _evidence(title, "Lantern Opera and Other Pieces", signals)
            evidence["group"]["secondary_types"] = [kind]
            return evidence
        assert _decision(album, candidate({"track_list", "track_count", "year"}))["state"] == "unresolved", kind
        assert _decision(album, candidate({"durations", "track_count"}))["state"] == "release_group", kind
        assert _decision(album, candidate({"track_list", "year"}, title="exact"))["state"] == "release_group", kind


def test_a_copy_album_decides_no_release_and_asks_nothing():
    # A stray copy of another local album's tracks (Tag warnings shows "Duplicate of ..."):
    # never a release of its own, and never a request for it.
    asked = []
    client = MusicBrainzClient(base_url="http://127.0.0.1:5050/ws/2", user_agent="Test",
                               get_json=lambda url, _agent, **_kwargs: (asked.append(url), (None, {}))[1])
    copy = {**_album("Ashen Wings"), "duplicate_of": {"album_id": 9, "album_key": "various::ashen wings"}}
    outcome = resolve_album_releases({"artist_mbid": ARTIST, "canonical_name": "Varrow", "local_name": "Varrow",
                                      "albums": [copy]}, client=client)
    assert outcome["classification"] == "complete"
    assert [(album["state"], album["diagnostic"]) for album in outcome["albums"]] == [("unresolved", "duplicate")]
    assert asked == []


def test_a_copy_beside_other_albums_is_set_aside_and_they_are_decided():
    copy = {**_album("Sacred Shore", album_id=2), "duplicate_of": {"album_id": 9, "album_key": "various::sacred shore"}}
    outcome = resolve_album_releases({"artist_mbid": ARTIST, "canonical_name": "Varrow", "local_name": "Varrow",
                                      "albums": [_album("Ashen Wings"), copy]}, client=_client())
    assert sorted((album["local_album_id"], album["state"], album["diagnostic"]) for album in outcome["albums"]) == [
        (1, "release", None), (2, "unresolved", "duplicate")]


def test_0410_sets_the_album_flag_reason_list_every_flag_writer_migration_sets():
    # 0410, 0413 and 0415 each set the same ten reasons, so whichever applies last keeps all.
    import re
    from pathlib import Path

    [migration] = Path(__file__).resolve().parents[2].glob("migrations/postgres/0410_*.sql")
    check = re.search(r"musicbrainz_contribution_flags_reason_check\s+(?:--[^\n]*\s+)?check \(reason in \(([^)]*)\)",
                      migration.read_text(encoding="utf-8")).group(1)
    assert set(re.findall(r"'([a-z_]+)'", check)) == {
        "missing_from_musicbrainz", "owner_marked", "musicbrainz_credit_differs", "musicbrainz_tracklist_malformed",
        "musicbrainz_track_length_missing", "musicbrainz_lengths_differ", "musicbrainz_incomplete",
        "musicbrainz_no_matching_edition", "credit_repeats_artist", "part_number_style"}


def test_an_album_left_undecided_names_no_release_that_shares_only_its_title_and_asks_nothing_more(monkeypatch):
    from music_app.services import musicbrainz_release_identity as module
    other = [("Else", 100), ("Other", 400), ("Third", 90)]

    def asked():
        client, urls = _client(remote_tracks=other), []
        get_json = client.get_json
        client.get_json = lambda url, *args, **kwargs: (urls.append(url), get_json(url, *args, **kwargs))[1]
        outcome = resolve_album_releases({"artist_mbid": ARTIST, "canonical_name": "Varrow", "local_name": "Varrow",
                                          "albums": [_album("Ashen Wings")]}, client=client)
        return outcome["albums"][0], urls

    album, urls = asked()

    assert album["state"] == "unresolved" and album["release_group_mbid"] is None, "a candidate decides nothing"
    assert album["candidates"] == [], "a release titled like the album with none of its songs is no candidate"
    assert album["local_track_count"] == len(TRACKS)
    monkeypatch.setattr(module, "attach_candidates", lambda *_args: None)
    assert asked()[1] == urls, "the same requests as without them"


def test_a_decided_album_and_one_whose_look_up_was_cut_short_name_no_candidates(monkeypatch):
    from music_app.services import musicbrainz_release_identity as module
    assert "candidates" not in _resolve(_album("Ashen Wings"))["albums"][0]
    assert _resolve(_album("Sacred Shore"))["albums"][0]["candidates"] == [], "no release is titled like it"
    monkeypatch.setattr(module, "_BASE_REQUESTS", 0)
    monkeypatch.setattr(module, "_REQUESTS_PER_ALBUM", 0)
    assert "candidates" not in _resolve(_album("Ashen Wings"))["albums"][0]


def _noted(leads):
    """An undecided album's candidates after the matcher met ``leads``: (group id, its compared songs or None)."""
    from types import SimpleNamespace

    from music_app.services import musicbrainz_release_candidates as candidates
    album = _album("Ashen Wings")
    mirror = SimpleNamespace(leads={})
    for number, (group, songs) in enumerate(leads, start=1):
        candidates.note(mirror, album, {"id": group, "title": "Ashen Wings"}, "exact", artist="Varrow",
                        year=1990 + number, track_count=len(TRACKS),
                        tracks=songs and [{"title": title, "length": seconds * 1000} for title, seconds in songs])
    result = {"local_album_id": 1, "state": "unresolved", "diagnostic": "tracks_differ"}
    candidates.attach(mirror, [album], [result], "Varrow")
    return [(item["release_group"]["id"], item["tracks_agree"], item["release_track_count"])
            for item in result["candidates"]]


def test_only_releases_whose_songs_support_them_are_candidates():
    longer, other_take = [*TRACKS, ("Encore", 100)], [(title, seconds + 60) for title, seconds in TRACKS]
    assert _noted([("titled-alike", None), ("two-of-three", [*TRACKS[:2], ("Else", 90)]), ("whole", longer),
                   ("one-of-three", [TRACKS[0], ("Else", 90), ("Other", 80)]), ("other-take", other_take),
                   ]) == [("whole", 3, 4), ("two-of-three", 2, 3)]


def test_at_most_five_candidates_are_kept_and_a_release_titled_alike_takes_no_ones_place():
    titled_alike = [(f"titled-{number}", None) for number in range(1, 8)]
    supported = [(f"group-{number}", TRACKS) for number in range(1, 8)]
    assert [group for group, _agree, _count in _noted([*titled_alike, *supported])] == [
        f"group-{number}" for number in range(1, 6)]


def test_a_release_credit_reads_as_one_line():
    from music_app.services.musicbrainz_release_candidates import credit_text
    assert credit_text([{"name": "Varrow", "join_phrase": " & "}, {"name": "Guest"}]) == "Varrow & Guest"
    assert credit_text([{"name": "Varrow"}, {"artist_name": "Guest"}]) == "Varrow, Guest"
    assert credit_text([]) is None
