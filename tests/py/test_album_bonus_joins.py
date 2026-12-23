"""The bonus-only join decision (album_bonus_joins): an album of a few bonus songs joins the larger album of the
same artist when one edition of their release group holds the songs of both, and stays apart, with the reason,
otherwise. Pure: albums, the matcher's results and the releases it read."""
from __future__ import annotations

from music_app.services.album_bonus_joins import bonus_join_decisions

GROUP = "00000000-0000-4000-8000-0000000000a1"


def _songs(first, count):
    # Song n is n seconds longer than three minutes: no two songs share a length.
    return [{"id": number, "title": f"Glass song {number}", "duration_seconds": 180 + 7 * number,
             "disc_number": None, "track_number": number - first + 1, "folder": "Orrin Vale/Glasswork"}
            for number in range(first, first + count)]


def _release(mbid, songs, *, recordings=None):
    return {"id": mbid, "release_group_mbid": GROUP, "media": [{"position": 1, "tracks": [
        {"position": place, "title": song["title"], "length": int(song["duration_seconds"] * 1000),
         "recording_id": (recordings or {}).get(place, f"rec-{song['title']}")}
        for place, song in enumerate(songs, start=1)]}]}


MAIN = _songs(1, 12)
BONUS = _songs(13, 4)
STANDARD = _release("00000000-0000-4000-8000-000000000012", MAIN)
EXPANDED = _release("00000000-0000-4000-8000-000000000016", MAIN + BONUS)


def _album(album_id, title, tracks):
    return {"id": album_id, "title": title, "tracks": [dict(track) for track in tracks]}


def _result(album_id, release, *, state="release"):
    return {"local_album_id": album_id, "state": state, "release_group_mbid": GROUP,
            "release_mbid": release["id"] if state == "release" else None}


def _decide(*pairs):
    albums = [album for album, _result in pairs]
    results = [result for _album, result in pairs]
    return {decision["bonus_album_id"]: decision for decision in bonus_join_decisions(
        albums, results, {release["id"]: release for release in (STANDARD, EXPANDED)})}


def test_a_bonus_album_on_the_edition_that_holds_both_joins_the_main_album():
    decided = _decide((_album(1, "Glasswork", MAIN), _result(1, STANDARD)),
                      (_album(2, "Glasswork (Arcade Exclusive)", BONUS), _result(2, EXPANDED)))
    assert decided == {2: {"bonus_album_id": 2, "main_album_id": 1, "state": "joined", "reason": None,
                           "release_mbid": EXPANDED["id"]}}


def test_an_album_with_no_larger_album_in_its_group_gets_no_decision():
    assert _decide((_album(1, "Glasswork", MAIN), _result(1, STANDARD))) == {}


def test_an_uncertain_match_never_joins():
    decided = _decide((_album(1, "Glasswork", MAIN), _result(1, STANDARD)),
                      (_album(2, "Glasswork (Arcade Exclusive)", BONUS), _result(2, EXPANDED, state="release_group")))
    assert decided[2]["state"] == "apart" and decided[2]["reason"] == "uncertain_match"
    assert decided[2]["main_album_id"] is None


def test_a_song_of_the_bonus_album_that_is_one_of_the_main_s_recordings_keeps_them_apart():
    # Within 2 s and under the same title: the main album's song, not a bonus.
    repeat = [{**BONUS[0], "title": MAIN[2]["title"], "duration_seconds": MAIN[2]["duration_seconds"] + 1.5}] + BONUS[1:]
    decided = _decide((_album(1, "Glasswork", MAIN), _result(1, STANDARD)),
                      (_album(2, "Glasswork (Arcade Exclusive)", repeat), _result(2, EXPANDED)))
    assert decided[2]["state"] == "apart" and decided[2]["reason"] == "songs_overlap"


def test_another_version_of_a_main_song_is_a_bonus_only_when_the_edition_lists_both():
    acoustic = {**BONUS[0], "title": f"{MAIN[2]['title']} (Acoustic)", "duration_seconds": 240}
    bonus = [acoustic] + BONUS[1:]
    listing_both = _release(EXPANDED["id"], MAIN + bonus)
    decided = {decision["bonus_album_id"]: decision for decision in bonus_join_decisions(
        [_album(1, "Glasswork", MAIN), _album(2, "Glasswork (Arcade Exclusive)", bonus)],
        [_result(1, STANDARD), _result(2, listing_both)], {STANDARD["id"]: STANDARD, listing_both["id"]: listing_both})}
    assert decided[2]["state"] == "joined"

    # The edition lists only the main version: the bonus album's song is that recording again, not a bonus.
    listing_one = _release(EXPANDED["id"], MAIN + BONUS[1:])
    decided = {decision["bonus_album_id"]: decision for decision in bonus_join_decisions(
        [_album(1, "Glasswork", MAIN), _album(2, "Glasswork (Arcade Exclusive)", bonus)],
        [_result(1, STANDARD), _result(2, listing_one)], {STANDARD["id"]: STANDARD, listing_one["id"]: listing_one})}
    assert decided[2]["state"] == "apart"


def test_a_bonus_album_on_an_edition_of_its_own_songs_only_stays_apart():
    own = _release("00000000-0000-4000-8000-000000000004", BONUS)
    decided = {decision["bonus_album_id"]: decision for decision in bonus_join_decisions(
        [_album(1, "Glasswork", MAIN), _album(2, "Glasswork (Arcade Exclusive)", BONUS)],
        [_result(1, STANDARD), _result(2, own)], {STANDARD["id"]: STANDARD, own["id"]: own})}
    assert decided[2]["state"] == "apart" and decided[2]["reason"] == "not_on_one_edition"


def test_two_main_albums_that_both_fit_keep_the_bonus_album_apart():
    decided = _decide((_album(1, "Glasswork", MAIN), _result(1, STANDARD)),
                      (_album(3, "Glasswork (copy)", MAIN), _result(3, STANDARD)),
                      (_album(2, "Glasswork (Arcade Exclusive)", BONUS), _result(2, EXPANDED)))
    assert decided[2]["state"] == "apart" and decided[2]["reason"] == "several_mains"


def test_a_copy_of_the_main_album_is_not_a_bonus_album():
    # Fewer songs, but all of them the main's: other copies and versions of the album stay as they are.
    decided = _decide((_album(1, "Glasswork", MAIN), _result(1, STANDARD)),
                      (_album(2, "Glasswork (sampler)", MAIN[:4]), _result(2, STANDARD)))
    assert decided[2]["state"] == "apart" and decided[2]["reason"] == "songs_overlap"


def test_the_matcher_s_outcome_carries_each_decision_with_both_sides_songs():
    from music_app.services.album_bonus_joins import add_bonus_joins, songs_signature

    main, bonus = _album(1, "Glasswork", MAIN), _album(2, "Glasswork (Arcade Exclusive)", BONUS)
    outcome = {"classification": "complete", "albums": [_result(1, STANDARD), _result(2, EXPANDED)],
               "releases": {STANDARD["id"]: STANDARD, EXPANDED["id"]: EXPANDED}}
    add_bonus_joins([main, bonus], outcome)
    assert outcome["bonus_joins"] == [{
        "bonus_album_id": 2, "main_album_id": 1, "state": "joined", "reason": None, "release_mbid": EXPANDED["id"],
        "bonus_track_ids": [13, 14, 15, 16], "bonus_signature": songs_signature(BONUS),
        "main_signature": songs_signature(MAIN)}]
    # Each side's songs in any order give one signature; a retagged song another.
    assert songs_signature(list(reversed(BONUS))) == songs_signature(BONUS)
    assert songs_signature([{**BONUS[0], "title": "Retitled"}, *BONUS[1:]]) != songs_signature(BONUS)
    assert songs_signature([{**song, "folder": "Orrin Vale/Moved"} for song in BONUS]) == songs_signature(BONUS), (
        "a move or rename keeps the songs")

    failed = {"classification": "retry", "albums": []}
    add_bonus_joins([main, bonus], failed)
    assert "bonus_joins" not in failed
