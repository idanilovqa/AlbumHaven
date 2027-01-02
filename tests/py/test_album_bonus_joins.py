"""The bonus-only join decision (album_bonus_joins): an album of bonus songs joins the main album of its release
group by its files' own track numbers, continuing after the main album's last or starting again at 1, and stays
apart, with the reason, otherwise. Pure: albums, the matcher's results and the releases it read."""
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
BONUS = _songs(13, 4)  # Tagged 1 to 4.
# The same songs tagged on from the main album's last number.
CONTINUED = [{**song, "track_number": song["id"]} for song in BONUS]
STANDARD = _release("00000000-0000-4000-8000-000000000012", MAIN)
EXPANDED = _release("00000000-0000-4000-8000-000000000016", MAIN + BONUS)


def _album(album_id, title, tracks):
    return {"id": album_id, "title": title, "tracks": [dict(track) for track in tracks]}


def _result(album_id, release, *, state="release"):
    return {"local_album_id": album_id, "state": state, "release_group_mbid": GROUP,
            "release_mbid": release["id"] if state == "release" else None}


def _numbered(*numbers, songs=BONUS):
    return [{**song, "track_number": number} for song, number in zip(songs, numbers)]


def _pair(bonus, release=EXPANDED, *, main=MAIN, main_edition=STANDARD, title="Glasswork (Arcade Exclusive)", **facts):
    """The decision for an album of ``bonus`` songs beside the main album."""
    decisions = bonus_join_decisions(
        [_album(1, "Glasswork", main), {**_album(2, title, bonus), **facts}],
        [_result(1, main_edition), _result(2, release)],
        {main_edition["id"]: main_edition, release["id"]: release})
    return {decision["bonus_album_id"]: decision for decision in decisions}.get(2)


def _decide(*pairs):
    albums = [album for album, _result in pairs]
    results = [result for _album, result in pairs]
    return {decision["bonus_album_id"]: decision for decision in bonus_join_decisions(
        albums, results, {release["id"]: release for release in (STANDARD, EXPANDED)})}


OWN = _release("00000000-0000-4000-8000-000000000004", BONUS)  # An edition of the bonus songs alone.


def test_songs_numbered_on_from_the_main_album_s_last_are_its_loose_bonus_tracks():
    assert _pair(CONTINUED) == {
        "bonus_album_id": 2, "main_album_id": 1, "state": "joined", "reason": None, "release_mbid": EXPANDED["id"],
        "bonus_disc": None, "bonus_places": [(1, 13), (1, 14), (1, 15), (1, 16)]}
    # A gap after the album's last number is no doubt about it.
    assert _pair(_numbered(14, 17, 18, 21))["state"] == "joined"
    # The files' numbers decide, not the disc the edition holds the songs on.
    decision = _pair(CONTINUED, _two_discs("00000000-0000-4000-8000-000000000026"))
    assert decision["bonus_disc"] is None and decision["bonus_places"] == [(2, 1), (2, 2), (2, 3), (2, 4)]


def _two_discs(mbid, title=None):
    release = _release(mbid, MAIN)
    release["media"].append({"position": 2, "title": title, "tracks": [
        {"position": place, "title": song["title"], "length": int(song["duration_seconds"] * 1000),
         "recording_id": f"rec-{song['title']}"} for place, song in enumerate(BONUS, start=1)]})
    return release


def test_songs_numbered_again_from_one_are_a_bonus_disc_of_the_album():
    decision = _pair(BONUS, _two_discs("00000000-0000-4000-8000-000000000026"))
    assert decision["state"] == "joined" and decision["bonus_disc"] == 2
    # The edition lists them after the album's songs on its one disc: a disc of the files all the same.
    decision = _pair(BONUS)
    assert decision["state"] == "joined" and decision["bonus_disc"] == 2
    assert decision["bonus_places"] == [(1, 13), (1, 14), (1, 15), (1, 16)]
    # After an album of two discs, the third.
    halves = [{**song, "disc_number": 1 if song["id"] <= 6 else 2,
               "track_number": song["id"] if song["id"] <= 6 else song["id"] - 6} for song in MAIN]
    assert _pair(BONUS, main=halves)["bonus_disc"] == 3


def test_numbers_that_are_missing_repeated_or_mixed_keep_the_albums_apart():
    for numbers in ((None,) * 4, (13, 14, None, 16), (13, 13, 14, 15), (1, 2, 13, 14), (1, 2, 4, 5), (5, 6, 7, 8)):
        decision = _pair(_numbered(*numbers))
        assert (decision["state"], decision["reason"]) == ("apart", "bonus_numbers_unclear"), numbers
    # The main album's last number is not known while one of its songs has none.
    unnumbered = [{**MAIN[0], "track_number": None}, *MAIN[1:]]
    assert _pair(CONTINUED, main=unnumbered)["reason"] == "bonus_numbers_unclear"
    # From 1 on two discs is not one bonus disc.
    spread = [{**song, "disc_number": 1 + index // 2, "track_number": 1 + index % 2} for index, song in enumerate(BONUS)]
    assert _pair(spread)["reason"] == "bonus_numbers_unclear"


def test_one_song_the_edition_does_not_list_leaves_the_main_album_the_main_album_and_two_do_not():
    def strange(count):
        return [{**song, "title": f"Unlisted take {song['id']}", "duration_seconds": 900 + 40 * song["id"]}
                if song["id"] <= count else song for song in MAIN]
    for bonus in (BONUS, CONTINUED):
        assert _pair(bonus, main=strange(1))["state"] == "joined"
        decision = _pair(bonus, main=strange(2))
        assert (decision["state"], decision["reason"]) == ("apart", "not_on_one_edition")


def test_a_bonus_as_large_as_the_main_album_or_larger_joins_it():
    for count in (12, 15):
        for start in (1, 13):
            songs = [{**song, "track_number": start + index} for index, song in enumerate(_songs(13, count))]
            edition = _release(EXPANDED["id"], MAIN + songs)
            # Whichever of the two is read first, the album on the edition's earlier places is the main one.
            for order in (1, -1):
                albums = [_album(1, "Glasswork", MAIN), _album(2, "Glasswork Extra", songs)][::order]
                results = [_result(1, STANDARD), _result(2, edition)][::order]
                joined = [decision for decision in bonus_join_decisions(
                    albums, results, {STANDARD["id"]: STANDARD, edition["id"]: edition}) if decision["state"] == "joined"]
                assert [(item["bonus_album_id"], item["main_album_id"]) for item in joined] == [(2, 1)]
                assert joined[0]["bonus_disc"] == (2 if start == 1 else None)


def test_without_an_edition_of_both_continuing_numbers_join_and_numbers_from_one_need_a_bonus_name():
    decision = _pair(CONTINUED, OWN)
    assert decision == {"bonus_album_id": 2, "main_album_id": 1, "state": "joined", "reason": None,
                        "release_mbid": None, "bonus_disc": None, "bonus_places": None}
    # Two albums of a group both start at 1: only a name says that one is the other's bonus.
    assert _pair(BONUS, OWN)["reason"] == "not_on_one_edition"
    for facts in ({"title": "Glasswork Bonus Disc"}, {"title": "Glasswork", "edition": "Bonus Tracks"}):
        decision = _pair(BONUS, OWN, **facts)
        assert decision["state"] == "joined" and decision["bonus_disc"] == 2 and decision["release_mbid"] is None
    # A name is no numbers.
    assert _pair(_numbered(2, 3, 4, 5), OWN, title="Glasswork Bonus Disc")["reason"] == "bonus_numbers_unclear"


def test_a_later_main_disc_in_a_folder_of_its_own_is_no_bonus_disc():
    def parts(title, bonus_title="Glasswork CD2"):
        edition = _two_discs("00000000-0000-4000-8000-000000000026", title)
        return bonus_join_decisions(
            [_album(1, "Glasswork CD1", MAIN), _album(2, bonus_title, BONUS)],
            [{**_result(1, edition), "disc_position": 1}, {**_result(2, edition), "disc_position": 2}],
            {edition["id"]: edition})
    # Two whole discs of one release under one album's name are that album (full discs, below).
    assert [(item["state"], item["bonus_disc"]) for item in parts(None)] == [("joined", 2)]
    assert {(item["bonus_album_id"], item["state"], item["reason"])
            for item in parts(None, "Marrow CD2")} == {(2, "apart", "main_disc")}
    assert [item["bonus_disc"] for item in parts("Bonus Disc")] == [2]
    assert [item["bonus_disc"] for item in parts(None, "Glasswork Bonus")] == [2]


NAMED = "Lantern Sessions"  # An extra disc with a name of its own.
IN_THE_ALBUM = "Orrin Vale/Glasswork/Lantern Sessions"


def _in(folder, songs=BONUS):
    return [{**song, "folder": folder} for song in songs]


def _named_disc(title, *, songs=BONUS, position=2):
    """An edition whose disc ``position`` has a title and other song titles than the files (another language)."""
    edition = _release("00000000-0000-4000-8000-000000000036", MAIN)
    disc = {"position": position, "title": title, "tracks": [
        {"position": place, "title": f"Verre {place}", "length": 900_000 + place, "recording_id": f"verre-{place}"}
        for place, _song in enumerate(songs, start=1)]}
    if position == 1:
        edition["media"][0]["position"] = 2
    return {**edition, "media": sorted([*edition["media"], disc], key=lambda medium: medium["position"])}


def test_an_extra_disc_with_a_name_of_its_own_in_the_album_s_folder_joins_the_album():
    decision = _pair(_in(IN_THE_ALBUM), OWN, title=NAMED)
    assert decision == {"bonus_album_id": 2, "main_album_id": 1, "state": "joined", "reason": None,
                        "release_mbid": None, "bonus_disc": 2, "bonus_places": None}
    # The album's own songs in a disc folder: the album's folder is the one above it.
    main = _in("Orrin Vale/Glasswork (2004)/CD1", MAIN)
    assert _pair(_in("Orrin Vale/Glasswork (2004)/CD2 - Lantern Sessions"), OWN, title=NAMED, main=main)["state"] == "joined"


def test_an_album_beside_another_or_under_the_artist_s_own_folder_is_not_its_disc():
    for folder in ("Orrin Vale/Lantern Sessions", "Orrin Vale/Glasswork", "Orrin Vale/Glasswork II", None):
        assert _pair(_in(folder), OWN, title=NAMED)["reason"] == "not_on_one_edition", folder
    # Only some of the songs are in the album's folder.
    split = [*_in(IN_THE_ALBUM)[:2], *_in("Orrin Vale/Lantern Sessions")[2:]]
    assert _pair(split, OWN, title=NAMED)["reason"] == "not_on_one_edition"
    # Songs that lie loose in the artist's folder make it no album's folder.
    loose = _in("Orrin Vale", MAIN)
    assert _pair(_in("Orrin Vale/Lantern Sessions"), OWN, title=NAMED, main=loose)["reason"] == "not_on_one_edition"
    # The album's own title with an edition is no name of a disc.
    assert _pair(_in(IN_THE_ALBUM), OWN, title="Glasswork (Remastered)")["reason"] == "not_on_one_edition"


def test_an_extra_disc_an_edition_names_joins_the_album_though_its_song_titles_pair_with_nothing():
    decision = _pair(BONUS, _named_disc("Lántern sessions"), title=NAMED)
    assert (decision["state"], decision["main_album_id"], decision["bonus_disc"]) == ("joined", 1, 2)
    assert decision["release_mbid"] is None and decision["bonus_places"] is None
    # Another name, another number of songs, or the first disc says nothing.
    for edition in (_named_disc("Harbour Sessions"), _named_disc(NAMED, songs=_songs(13, 5)),
                    _named_disc(NAMED, position=1)):
        assert _pair(BONUS, edition, title=NAMED)["reason"] == "not_on_one_edition"


def test_no_folder_joins_against_the_edition_and_no_disc_name_of_an_edition_without_a_title_two_main_discs():
    strange = [{**song, "title": f"Unlisted take {song['id']}", "duration_seconds": 900 + 40 * song["id"]}
               if song["id"] <= 2 else song for song in MAIN]
    assert _pair(_in(IN_THE_ALBUM), main=strange, title=NAMED)["reason"] == "not_on_one_edition"
    for edition in (_two_discs("00000000-0000-4000-8000-000000000026"), _named_disc(NAMED)):
        assert _discs("Glasswork", NAMED, edition=edition) == {2: ("apart", None, "main_disc")}
        # In the album's own folder a disc with a name of its own is its extra disc.
        assert _discs("Glasswork", NAMED, edition=edition, bonus=_in(IN_THE_ALBUM)) == {2: ("joined", 1, 2)}


def _discs(main_title, bonus_title, *, edition=None, main=MAIN, bonus=BONUS, main_facts=None, **facts):
    """The decisions for two albums the matcher holds for discs 1 and 2 of one release."""
    edition = edition or {**_two_discs("00000000-0000-4000-8000-000000000026"), "title": "Glasswork"}
    decided = bonus_join_decisions(
        [{**_album(1, main_title, main), **(main_facts or {})}, {**_album(2, bonus_title, bonus), **facts}],
        [{**_result(1, edition), "disc_position": 1}, {**_result(2, edition), "disc_position": 2}],
        {edition["id"]: edition})
    return {item["bonus_album_id"]: (item["state"], item["main_album_id"], item["bonus_disc"] or item["reason"])
            for item in decided}


def test_copies_of_the_album_s_songs_in_another_folder_do_not_hide_its_own_folder():
    # Two discs in the album's folder, five of the songs again in a folder of loose songs, the extra disc in "CD3".
    main = [{**song, "disc_number": 1 + (song["id"] > 6), "folder": f"Orrin Vale/Glasswork/CD{1 + (song['id'] > 6)}"}
            for song in MAIN]
    copies = [{**song, "id": 100 + song["id"], "folder": "Various/Road songs"} for song in main[:5]]
    bonus = _in("Orrin Vale/Glasswork/CD3 Bonus")
    for edition in (OWN, EXPANDED):
        decision = _pair(bonus, edition, title="The Glasswork Tapes", main=[*main, *copies])
        assert (decision["state"], decision["main_album_id"], decision["bonus_disc"]) == ("joined", 1, 3)
    assert _discs("Glasswork", "The Glasswork Tapes", main=[*main, *copies], bonus=bonus) == {2: ("joined", 1, 3)}
    # The folder's number holds though the album's own songs carry no disc number.
    untagged = [{**song, "disc_number": None} for song in main]
    assert _pair(bonus, OWN, title="The Glasswork Tapes", main=untagged)["bonus_disc"] == 3
    # A folder that holds only copies of some songs is not the album's.
    beside = _in("Orrin Vale/Glasswork II/Tapes")
    stray = [{**song, "folder": "Orrin Vale/Glasswork II"} for song in copies]
    assert _pair(beside, OWN, title="The Tapes", main=[*main, *stray])["reason"] == "not_on_one_edition"


def test_an_album_kept_in_two_whole_copies_still_gets_its_extra_disc():
    copy = [{**song, "id": 100 + song["id"], "folder": "Backup/Glasswork"} for song in MAIN]
    named = {**_two_discs("00000000-0000-4000-8000-000000000026", "Cień Sessions"), "title": "Glasswork"}
    decision = _pair(_in("Orrin Vale/Cien Sessions"), named, title="Cien Sessions", main=[*MAIN, *copy])
    assert (decision["state"], decision["main_album_id"], decision["bonus_disc"]) == ("joined", 1, 2)
    bonus = _in("Orrin Vale/Cien Sessions")
    assert _discs("Glasswork", "Cien Sessions", edition=named, main=[*MAIN, *copy], bonus=bonus) == {2: ("joined", 1, 2)}
    # The files' titles pair with nothing: the disc's name and number of songs say it.
    foreign = {**_named_disc("Cień Sessions"), "title": "Glasswork (Expanded)"}
    assert _discs("Glasswork", "Cien Sessions", edition=foreign, main=[*MAIN, *copy], bonus=bonus) == {2: ("joined", 1, 2)}


def test_the_named_albums_of_a_box_are_no_extra_discs_of_one_another():
    box = {**_two_discs("00000000-0000-4000-8000-000000000026", NAMED), "title": "Orrin Vale: The First Years"}
    assert _discs("Glasswork", NAMED, edition=box) == {2: ("apart", None, "main_disc")}


def test_a_disc_number_in_the_title_says_which_is_the_album_and_which_its_extra_disc():
    first, second = "Glasswork - Cd1", "Glasswork - Cd2 - Live In Marrow"
    folders = {"main": _in("Orrin Vale/Glasswork/Cd1", MAIN), "bonus": _in("Orrin Vale/Glasswork/Cd2")}
    assert _discs(first, second, **folders) == {2: ("joined", 1, 2)}
    assert _discs(first, "Glasswork [Limited Edition] (CD 2: Live In Marrow)", **folders) == {2: ("joined", 1, 2)}
    # Never the wrong way round, whatever the edition's order and the size: disc 1 is no extra of disc 2.
    turned = _release("00000000-0000-4000-8000-000000000056", BONUS)
    turned["media"].append({"position": 2, "title": "Bonus Disc", "tracks": _release("x", MAIN)["media"][0]["tracks"]})
    assert 1 not in {key for key, (state, *_rest) in _discs(first, second, edition=turned, **folders).items()
                     if state == "joined"}
    swapped = bonus_join_decisions(
        [_album(1, first, BONUS), _album(2, second, MAIN)], [_result(1, EXPANDED), _result(2, EXPANDED)],
        {EXPANDED["id"]: EXPANDED})
    assert [item for item in swapped if item["bonus_album_id"] == 1 and item["state"] == "joined"] == []


def test_whole_discs_of_one_release_under_one_albums_name_are_one_album():
    """Each album is a whole disc of the release in its order: the later disc joins the earlier as that disc."""
    for first, second in (("Glasswork - Cd1", "Glasswork - Cd2"), ("Glasswork (CD 1)", "Glasswork (CD 2) [Remastered]"),
                          ("Glasswork Volume 1", "Glasswork Volume 2"), ("Glasswork CD1 - Day", "Glasswork CD2 - Night"),
                          ('Glasswork "Part One:', 'Glasswork "Part Two:')):
        assert _discs(first, second) == {2: ("joined", 1, 2)}, (first, second)
    edition = {**_two_discs("00000000-0000-4000-8000-000000000026"), "title": "Glasswork"}
    (decision,) = bonus_join_decisions(
        [_album(1, 'Glasswork "Part One:', MAIN), _album(2, 'Glasswork "Part Two:', BONUS)],
        [{**_result(1, edition), "disc_position": 1}, {**_result(2, edition), "disc_position": 2}],
        {edition["id"]: edition})
    assert decision["release_mbid"] == edition["id"]
    assert decision["bonus_places"] == [(2, 1), (2, 2), (2, 3), (2, 4)]
    # The earlier disc is the album whatever the albums' order and sizes.
    (turned,) = bonus_join_decisions(
        [_album(2, "Glasswork CD2", MAIN), _album(1, "Glasswork CD1", BONUS)],
        [{**_result(2, edition), "disc_position": 1}, {**_result(1, edition), "disc_position": 2}],
        {edition["id"]: edition})
    assert (turned["bonus_album_id"], turned["main_album_id"], turned["bonus_disc"]) == (1, 2, 2)


def test_discs_of_one_release_that_are_less_than_whole_discs_of_one_album_stay_as_they_are():
    apart = {2: ("apart", None, "main_disc")}
    # Titles of two albums: a box, or two albums on one release.
    assert _discs("Glasswork CD1", "Marrow CD2 - Night") == apart
    # A disc that lacks a song, has its songs in another order, or is numbered otherwise.
    assert _discs("Glasswork CD1", "Glasswork CD2", bonus=BONUS[:3]) != {2: ("joined", 1, 2)}
    assert _discs("Glasswork CD1", "Glasswork CD2", main=MAIN[:11]) == apart
    swapped = [{**BONUS[1], "track_number": 1}, {**BONUS[0], "track_number": 2}, *BONUS[2:]]
    assert _discs("Glasswork CD1", "Glasswork CD2", bonus=swapped) == apart
    assert _discs("Glasswork CD1", "Glasswork CD2", bonus=_numbered(1, 2, 3, 3)) == {
        2: ("apart", None, "bonus_numbers_unclear")}
    # Two albums the matcher holds for the same disc.
    edition = {**_two_discs("00000000-0000-4000-8000-000000000026"), "title": "Glasswork"}
    copy = [{**song, "id": 100 + song["id"]} for song in BONUS]
    decided = bonus_join_decisions(
        [_album(1, "Glasswork CD1", MAIN), _album(2, "Glasswork CD2", BONUS), _album(3, "Glasswork CD2", copy)],
        [{**_result(1, edition), "disc_position": 1}, {**_result(2, edition), "disc_position": 2},
         {**_result(3, edition), "disc_position": 2}], {edition["id"]: edition})
    assert [item for item in decided if item["state"] == "joined"] == []


def test_later_discs_join_the_album_that_holds_several_discs_of_the_release_not_one_another():
    """Folders named after their discs are one album from the scan on: it holds discs 1 and 2, no single one."""
    edition = {**_two_discs("00000000-0000-4000-8000-000000000026"), "title": "Glasswork"}
    discs = [_songs(first, 4) for first in (21, 31)]
    edition["media"] += [{"position": place, "tracks": _release("", songs)["media"][0]["tracks"]}
                         for place, songs in enumerate(discs, start=3)]
    both = [*MAIN, *({**song, "id": 200 + song["id"], "disc_number": 2} for song in BONUS)]
    decided = bonus_join_decisions(
        [_album(1, "Glasswork", both), _album(3, "Glasswork (CD 3)", discs[0]), _album(4, "Glasswork (CD 4)", discs[1])],
        [{**_result(1, edition), "disc_position": None}, {**_result(3, edition), "disc_position": 3},
         {**_result(4, edition), "disc_position": 4}], {edition["id"]: edition})
    assert [(item["bonus_album_id"], item["state"], item["main_album_id"], item["bonus_disc"]) for item in decided] == [
        (3, "joined", 1, 3), (4, "joined", 1, 4)]


def test_a_box_of_albums_stays_apart_unless_every_album_is_titled_as_the_box_is():
    """A box is one release whose discs are albums of their own, each under its own title. Its albums are no discs
    of one another, whole discs or not."""
    box = {**_two_discs("00000000-0000-4000-8000-000000000026"), "title": "Orrin Vale: The First Years"}
    assert _discs("Glasswork", "Marrow", edition=box) == {2: ("apart", None, "main_disc")}
    # A release titled as the album of its first disc is that album: its later disc is a disc of it under any name.
    named_like_first = {**box, "title": "Glasswork"}
    assert _discs("Glasswork", "Marrow", edition=named_like_first) == {2: ("joined", 1, 2)}
    assert _discs("Glasswork", "Glasswork Sessions", edition=named_like_first) == {2: ("joined", 1, 2)}
    # Titled as the album of a later disc, it names no album its first disc belongs to.
    assert _discs("Marrow", "Glasswork", edition=named_like_first) == {2: ("apart", None, "main_disc")}


def test_a_disc_under_its_own_name_is_a_disc_of_the_album_titled_as_the_release():
    """One album is the release's first disc under the release's title, another its second disc under that disc's
    own name: one album of two discs."""
    for first, second in (("Glasswork", "Live In Marrow"), ("Glasswork (Deluxe Edition)", "Live In Marrow"),
                          ("Glasswork", "CD2 - Live In Marrow"), ("Glasswork CD1", "Glasswork CD2 - Live In Marrow")):
        assert _discs(first, second) == {2: ("joined", 1, 2)}, (first, second)
    # A title that numbers a disc of another album names that album.
    assert _discs("Glasswork", "Marrow CD2") == {2: ("apart", None, "main_disc")}
    # Less than its whole disc in order, it stays as it was.
    assert _discs("Glasswork", "Live In Marrow", bonus=BONUS[:3]) != {2: ("joined", 1, 2)}
    swapped = [{**BONUS[1], "track_number": 1}, {**BONUS[0], "track_number": 2}, *BONUS[2:]]
    assert _discs("Glasswork", "Live In Marrow", bonus=swapped) == {2: ("apart", None, "main_disc")}


def test_every_later_disc_under_its_own_name_joins_the_album_of_the_first_and_no_disc_is_joined_twice():
    third = _songs(17, 3)
    edition = {**_two_discs("00000000-0000-4000-8000-000000000036"), "title": "Glasswork"}
    edition["media"].append({"position": 3, "title": None, "tracks": _release("x", third)["media"][0]["tracks"]})
    decided = bonus_join_decisions(
        [_album(3, "Live In Marrow", third), _album(1, "Glasswork", MAIN), _album(2, "Night Takes", BONUS)],
        [{**_result(number, edition), "disc_position": number} for number in (3, 1, 2)], {edition["id"]: edition})
    assert sorted((item["bonus_album_id"], item["state"], item["main_album_id"], item["bonus_disc"])
                  for item in decided) == [(2, "joined", 1, 2), (3, "joined", 1, 3)]
    # Two albums held for the same disc: neither is joined.
    copy = [{**song, "id": 100 + song["id"]} for song in BONUS]
    twice = bonus_join_decisions(
        [_album(1, "Glasswork", MAIN), _album(2, "Live In Marrow", BONUS), _album(3, "Live In Marrow", copy)],
        [{**_result(1, edition), "disc_position": 1}, {**_result(2, edition), "disc_position": 2},
         {**_result(3, edition), "disc_position": 2}], {edition["id"]: edition})
    assert [item for item in twice if item["state"] == "joined"] == []


def _held(titles, positions, *, release_title):
    """The decisions for albums the matcher holds for the named discs of one three-disc release."""
    third = _songs(17, 3)
    edition = {**_two_discs("00000000-0000-4000-8000-000000000046"), "title": release_title}
    edition["media"].append({"position": 3, "title": None, "tracks": _release("x", third)["media"][0]["tracks"]})
    songs = {1: MAIN, 2: BONUS, 3: third}
    decided = bonus_join_decisions(
        [_album(position, title, songs[position]) for title, position in zip(titles, positions)],
        [{**_result(position, edition), "disc_position": position} for position in positions],
        {edition["id"]: edition})
    return sorted((item["bonus_album_id"], item["state"], item["reason"], item["main_album_id"], item["release_mbid"],
                   item["bonus_disc"]) for item in decided), edition["id"]


def test_every_reason_a_decision_is_stored_with_is_one_the_table_takes():
    import re
    from pathlib import Path

    from music_app.services.album_bonus_joins import _REASONS

    checks = [re.search(r"add constraint album_bonus_joins_reason_check check \(reason in \(([^)]*)\)", text)
              for text in (path.read_text(encoding="utf-8") for path in sorted(
                  (Path(__file__).resolve().parents[2] / "migrations" / "postgres").glob("*.sql")))]
    taken = set(re.findall(r"'([a-z_]+)'", [check for check in checks if check][-1].group(1)))
    assert {*_REASONS, "box_volumes"} <= taken


def test_the_volumes_of_a_box_are_albums_of_their_own_and_keep_the_box_and_their_disc():
    """Each album is titled as the box, then its volume's number, then a name of its own."""
    for titles in (("Cellar Tapes Volume 1: Early Rooms", "Cellar Tapes Volume 2: Night Rooms",
                    "Cellar Tapes Volume 3: Last Rooms"),
                   ("Cellar Tapes I: Early Rooms", "Cellar Tapes II - Night Rooms", "Cellar Tapes III. Last Rooms"),
                   ("cellar tapes vol. 1 - Early Rooms", "Cellar Tapes Part 2: Night Rooms", "Cellar Tapes 3: Last Rooms")):
        decided, box = _held(titles, (1, 2, 3), release_title="Cellar Tapes")
        assert decided == [(position, "apart", "box_volumes", None, box, position) for position in (1, 2, 3)], titles
    # Two of its volumes are enough, whichever discs they are.
    decided, box = _held(("Cellar Tapes Volume 2: Night Rooms", "Cellar Tapes Volume 3: Last Rooms"), (2, 3),
                         release_title="Cellar Tapes")
    assert decided == [(position, "apart", "box_volumes", None, box, position) for position in (2, 3)]


def test_discs_numbered_as_volumes_without_names_of_their_own_are_one_album():
    for titles in (("Cellar Tapes Vol. 1", "Cellar Tapes Vol. 2", "Cellar Tapes Vol. 3"),
                   # A word that reads as a number is none without "Volume" before it or a dash or colon after it.
                   ("Cellar Tapes", "Cellar Tapes I Kept", "Cellar Tapes V Sides"),
                   ("Cellar Tapes", "Cellar Tapes Volume 2: Night Rooms", "Cellar Tapes (Disc 3)")):
        decided, box = _held(titles, (1, 2, 3), release_title="Cellar Tapes")
        assert decided == [(2, "joined", None, 1, box, 2), (3, "joined", None, 1, box, 3)], titles


def test_albums_under_different_names_are_one_by_the_release_s_title_only_from_its_first_disc():
    """Held for discs 2 and 3 alone, the album titled as the release is not the release's first disc."""
    decided, box = _held(("Cellar Tapes", "Night Rooms"), (1, 3), release_title="Cellar Tapes")
    assert decided == [(3, "joined", None, 1, box, 3)]
    decided, _box = _held(("Cellar Tapes", "Night Rooms"), (2, 3), release_title="Cellar Tapes")
    assert [item for item in decided if item[1] == "joined"] == []
    # Under one name before the disc's number they are that album's discs, whichever it holds.
    decided, box = _held(("Cellar Tapes CD2", "Cellar Tapes CD3"), (2, 3), release_title="Cellar Tapes")
    assert decided == [(3, "joined", None, 2, box, 3)]


def test_three_whole_discs_of_one_release_join_the_album_of_the_first():
    third = _songs(17, 3)
    edition = {**_two_discs("00000000-0000-4000-8000-000000000036"), "title": "Glasswork"}
    edition["media"].append({"position": 3, "title": None, "tracks": _release("x", third)["media"][0]["tracks"]})
    decided = bonus_join_decisions(
        [_album(1, "Glasswork CD1", MAIN), _album(2, "Glasswork CD2", BONUS), _album(3, "Glasswork CD3", third)],
        [{**_result(number, edition), "disc_position": number} for number in (1, 2, 3)], {edition["id"]: edition})
    assert sorted((item["bonus_album_id"], item["state"], item["main_album_id"], item["bonus_disc"])
                  for item in decided) == [(2, "joined", 1, 2), (3, "joined", 1, 3)]


def test_the_name_of_an_extra_disc():
    from music_app.services.album_bonus_joins import own_disc_name

    for title, main, edition, name in (
            ("Glasswork - Cd2 - Live In Marrow", "Glasswork - Cd1", None, "Live In Marrow"),
            ("CD2 - Lantern Sessions", "Glasswork", None, "Lantern Sessions"),
            ("Glasswork CD2 (Bonus Disc)", "Glasswork CD1", None, ""), ("Glasswork CD2 Bonus", "Glasswork", None, ""),
            ("Glasswork [Deluxe Edition] CD2", "Glasswork", None, ""), ("CD2", "Glasswork", None, ""),
            ("Ember/Ash", "Ember/Ash", "Ash", "Ash"), ("Ember / Ash (Ash)", "Ember / Ash (Ember)", "ash", "ash"),
            ("Ember/Ash", "Ember/Ash", "Deluxe Edition", ""), ("Ember/Ash", "Ember/Ash", None, ""),
            ("Glasswork", "Glasswork", "Remastered", ""), ("Glasswork", "Glasswork", "Glasswork", "")):
        assert own_disc_name(title, main, edition) == name, title


def test_two_bonus_albums_numbered_on_from_each_other_both_join_the_main_album():
    second = [{**song, "track_number": song["id"]} for song in _songs(17, 3)]
    edition = _release(EXPANDED["id"], MAIN + BONUS + second)
    decided = {decision["bonus_album_id"]: decision for decision in bonus_join_decisions(
        [_album(1, "Glasswork", MAIN), _album(2, "Glasswork Extra", CONTINUED), _album(3, "Glasswork More", second)],
        [_result(1, STANDARD), _result(2, edition), _result(3, edition)],
        {STANDARD["id"]: STANDARD, edition["id"]: edition})}
    assert {key: item["main_album_id"] for key, item in decided.items()} == {2: 1, 3: 1}


def test_an_album_alone_in_its_group_gets_no_decision():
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
        "main_signature": songs_signature(MAIN), "main_track_ids": sorted(song["id"] for song in MAIN), "bonus_disc": 2,
        "bonus_places": [{"track_id": 13, "disc": 1, "position": 13}, {"track_id": 14, "disc": 1, "position": 14},
                         {"track_id": 15, "disc": 1, "position": 15}, {"track_id": 16, "disc": 1, "position": 16}]}]
    # A song an earlier join put on the main album is not one of its own.
    earlier = {**main, "bonus_joins": [{"track_ids": [MAIN[-1]["id"]]}]}
    outcome.pop("bonus_joins")
    add_bonus_joins([earlier, bonus], outcome)
    assert outcome["bonus_joins"][0]["main_track_ids"] == sorted(song["id"] for song in MAIN[:-1])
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
                "albums": [{**_result(1, release_for_main), "local_album_id": 1, "signals": [],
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


def test_a_set_that_gives_songs_to_a_joined_record_keeps_only_its_own_songs_places():
    """The songs left in one folder were found on one edition; two of them are a joined album's, on its own edition.
    Each song has one set and one place on an edition: its title is proposed once."""
    from music_app.services.album_bonus_joins import joined_leftovers
    from music_app.services.musicbrainz_leftovers import edition_set

    whole = edition_set(BONUS, STANDARD, EXPANDED)
    record = {"release_mbid": OWN["id"], "track_ids": [13, 14], "edition": OWN}
    again = {**record, "track_ids": [14]}  # A song two records name is the first one's.

    sets = joined_leftovers([whole], BONUS[:2], [record, again], STANDARD)

    assert [(entry["release_mbid"], entry["track_ids"], [place["track_id"] for place in entry["edition_tracks"]])
            for entry in sets] == [(EXPANDED["id"], [15, 16], [15, 16]), (OWN["id"], [13, 14], [13, 14])]
