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
    # The edition lists the bonus songs after the album's own on its one disc: loose bonus tracks, no bonus disc.
    assert decided == {2: {"bonus_album_id": 2, "main_album_id": 1, "state": "joined", "reason": None,
                           "release_mbid": EXPANDED["id"], "bonus_disc": None,
                           "bonus_places": [(1, 13), (1, 14), (1, 15), (1, 16)]}}


def _two_discs(mbid):
    release = _release(mbid, MAIN)
    release["media"].append({"position": 2, "tracks": [
        {"position": place, "title": song["title"], "length": int(song["duration_seconds"] * 1000),
         "recording_id": f"rec-{song['title']}"} for place, song in enumerate(BONUS, start=1)]})
    return release


def _decide_on(edition, main_disc):
    decided = bonus_join_decisions(
        [_album(1, "Glasswork", MAIN), _album(2, "Glasswork Bonus Disc", BONUS)],
        [{**_result(1, STANDARD), "main_disc": main_disc}, _result(2, edition)],
        {STANDARD["id"]: STANDARD, edition["id"]: edition})
    return decided[0]


def test_bonus_songs_on_a_disc_of_their_own_after_the_main_discs_are_the_edition_s_bonus_disc():
    edition = _two_discs("00000000-0000-4000-8000-000000000026")
    decision = _decide_on(edition, {"main_disc_count": 1, "source": "single_disc"})
    assert decision["state"] == "joined"
    assert decision["bonus_places"] == [(2, 1), (2, 2), (2, 3), (2, 4)]
    assert decision["bonus_disc"] == 2


def test_a_disc_is_a_bonus_disc_only_by_the_matcher_s_main_disc_count():
    edition = _two_discs("00000000-0000-4000-8000-000000000026")
    # No count for the main album: every disc is a main disc, the songs are loose bonus tracks.
    assert _decide_on(edition, None)["bonus_disc"] is None
    # The main album's songs fill more discs than the matcher counts as main: not decided here.
    spread = _two_discs("00000000-0000-4000-8000-000000000036")
    spread["media"].insert(1, {"position": 2, "tracks": spread["media"][0]["tracks"][6:]})
    spread["media"][0] = {"position": 1, "tracks": spread["media"][0]["tracks"][:6]}
    spread["media"][2]["position"] = 3
    for medium in spread["media"][:2]:
        medium["tracks"] = [{**track, "position": place} for place, track in enumerate(medium["tracks"], start=1)]
    decision = _decide_on(spread, {"main_disc_count": 1, "source": "fewest_discs"})
    assert decision["state"] == "joined" and decision["bonus_disc"] is None
    assert _decide_on(spread, {"main_disc_count": 2, "source": "original_release"})["bonus_disc"] == 3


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
        "main_signature": songs_signature(MAIN), "bonus_disc": None,
        "bonus_places": [{"track_id": 13, "disc": 1, "position": 13}, {"track_id": 14, "disc": 1, "position": 14},
                         {"track_id": 15, "disc": 1, "position": 15}, {"track_id": 16, "disc": 1, "position": 16}]}]
    # Each side's songs in any order give one signature; a retagged song another.
    assert songs_signature(list(reversed(BONUS))) == songs_signature(BONUS)
    assert songs_signature([{**BONUS[0], "title": "Retitled"}, *BONUS[1:]]) != songs_signature(BONUS)
    assert songs_signature([{**song, "folder": "Orrin Vale/Moved"} for song in BONUS]) == songs_signature(BONUS), (
        "a move or rename keeps the songs")

    failed = {"classification": "retry", "albums": []}
    add_bonus_joins([main, bonus], failed)
    assert "bonus_joins" not in failed


# The joined album (after the separation pass applied the join): the main album holds the bonus songs too, in
# their own folder, and its context names the record (album_bonus_joins) with the record's edition.
JOINED_BONUS = [{**song, "folder": "Orrin Vale/Glasswork (Arcade Exclusive)"} for song in BONUS]


def _rematch(monkeypatch, release_for_main, *, album=None):
    """resolve_album_releases for the joined album, its matching (_resolve) standing in: it decides
    ``release_for_main`` from the songs it is given, and the tracks it saw are returned."""
    from music_app.services import musicbrainz_release_identity as module
    from music_app.services.musicbrainz_track_order import pair_tracks

    seen = []

    def resolve(_context, albums, _mirror):
        seen.append([int(track["id"]) for track in albums[0]["tracks"]])
        tracks = albums[0]["tracks"]
        best = pair_tracks(tracks, release_for_main)
        return {"classification": "complete", "release_groups": {}, "releases": {release_for_main["id"]: release_for_main},
                "albums": [{**_result(1, release_for_main), "local_album_id": 1,
                            "edition": module._edition_fields(best, tracks, release_for_main)}]}

    class Offline:
        def __init__(self, _client):
            pass

        def call(self, *_args, **_kwargs):
            return None

    monkeypatch.setattr(module, "_resolve", resolve)
    monkeypatch.setattr(module, "_LeftoverMirror", Offline)
    monkeypatch.setattr(module, "identify_by_disc_toc", lambda album, _client: album)
    context = {"artist_mbid": "00000000-0000-4000-8000-0000000000ff", "local_name": "", "albums": [album or {
        **_album(1, "Glasswork", MAIN + JOINED_BONUS),
        "bonus_joins": [{"release_mbid": EXPANDED["id"], "track_ids": [13, 14, 15, 16], "edition": EXPANDED}]}]}
    class Client:
        def get_json(self, *_args, **_kwargs):
            raise AssertionError("no request")

    return module.resolve_album_releases(context, client=Client()), seen


def test_a_joined_album_s_edition_is_chosen_by_the_main_album_s_songs_and_its_bonus_songs_keep_the_label(
        monkeypatch):
    outcome, seen = _rematch(monkeypatch, STANDARD)
    assert seen == [list(range(1, 13))], "the joined songs take no part in choosing the edition"
    result = outcome["albums"][0]
    assert result["release_mbid"] == STANDARD["id"], "the main album keeps its own edition"
    assert [entry["outcome"] for entry in result["leftovers"]] == ["other_edition"]
    entry = result["leftovers"][0]
    assert entry["release_mbid"] == EXPANDED["id"], "the label links the record's edition"
    assert entry["track_ids"] == [13, 14, 15, 16]
    assert [(place["track_id"], place["release_position"]) for place in entry["edition_tracks"]] == [
        (13, 13), (14, 14), (15, 15), (16, 16)]
    assert [pair.get("local_track_id") for pair in result["edition"]["track_pairing"]] == list(range(1, 13))


def test_a_joined_song_the_main_album_s_edition_lists_takes_its_place_there_without_a_label(monkeypatch):
    # The main album's edition lists one of the bonus songs (song 13) at its end.
    with_one = _release("00000000-0000-4000-8000-000000000013", MAIN + BONUS[:1])
    outcome, seen = _rematch(monkeypatch, with_one)
    assert seen == [list(range(1, 13))]
    result = outcome["albums"][0]
    assert result["release_mbid"] == with_one["id"]
    assert sorted((pair["local_track_id"], pair["release_position"]) for pair in result["edition"]["track_pairing"]) == [
        (number, number) for number in range(1, 14)], "song 13 at the edition's place 13"
    assert result["edition"]["unpaired_release_positions"] == []
    assert [entry["track_ids"] for entry in result["leftovers"]] == [[14, 15, 16]]
    assert result["leftovers"][0]["outcome"] == "other_edition"
    assert result["leftovers"][0]["release_mbid"] == EXPANDED["id"]


def test_an_album_that_holds_no_joined_song_is_decided_as_it_was_before_joins_were_read(monkeypatch):
    """The matcher's version stays: a join's record changes a decision only once its songs are on the main album,
    which the separation pass does. An album with no record, and a main album whose record is not applied yet,
    are given to the matching whole and get the decision an album without the ``bonus_joins`` field gets."""
    import copy

    plain = _album(1, "Glasswork", MAIN)
    before = _rematch(monkeypatch, STANDARD, album=copy.deepcopy(plain))
    for records in (None, [], [{"release_mbid": EXPANDED["id"], "track_ids": [13, 14, 15, 16], "edition": EXPANDED}]):
        after = _rematch(monkeypatch, STANDARD, album={**copy.deepcopy(plain), "bonus_joins": records})
        assert after == before, records
    assert before[1] == [list(range(1, 13))] and before[0]["albums"][0]["leftovers"] == []
