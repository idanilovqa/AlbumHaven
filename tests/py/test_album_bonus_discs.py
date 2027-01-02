"""A local album that is the bonus disc of another local album's edition (album grouping).

The candidates are the release groups the same artist's other albums are decided to, with each group's stored
releases (0408: track titles per "<medium>:<position>"). A medium is a bonus disc when it comes after the
fewest media any release of its group has. An album that is one disc locally is that bonus disc when its tracks
agree with exactly one such medium. The plan of the Edits Queue item puts both albums under the main album's
folder, as subtitled CD folders, and gives the bonus tracks the main album's tags with their disc.
"""
from __future__ import annotations

from music_app.services.album_bonus_discs import bonus_disc_plan, find_bonus_disc

MAIN = ["Glass Stairwell", "Lower Ground", "Basement Choir", "Fire Exit", "Ten Floors Below"]
BONUS = ["Night One", "Night Two", "Night Three", "Night Four", "Night Five", "Night Six"]


def _local(titles, *, disc=None):
    return [{"title": title, "track_number": number, "disc_number": disc, "duration_seconds": 200}
            for number, title in enumerate(titles, 1)]


def _release(mbid, *media):
    return {"release_mbid": mbid, "title": "Ten Floors Below",
            "tracks": {f"{medium}:{position}": [f"rec-{medium}-{position}", title]
                       for medium, titles in enumerate(media, 1) for position, title in enumerate(titles, 1)}}


def _group(*releases, main_release="single", main_album_key="lanternfish orchard::ten floors below"):
    return {"release_group_mbid": "group-1", "main_album_key": main_album_key, "main_release_mbid": main_release,
            "releases": list(releases)}


def test_an_album_matching_the_second_disc_of_a_two_cd_edition_is_its_bonus_disc():
    group = _group(_release("single", MAIN), _release("deluxe", MAIN, BONUS))
    assert find_bonus_disc(_local(BONUS), [group]) == {
        "release_group_mbid": "group-1", "release_mbid": "deluxe", "disc_position": 2,
        "main_album_key": "lanternfish orchard::ten floors below"}


def test_the_main_albums_own_edition_is_chosen_when_it_holds_the_bonus_disc():
    group = _group(_release("single", MAIN), _release("deluxe", MAIN, BONUS), _release("box", MAIN, BONUS),
                   main_release="box")
    assert find_bonus_disc(_local(BONUS), [group])["release_mbid"] == "box"


def test_no_bonus_disc_when_every_release_has_both_discs_or_the_album_fits_the_first_disc():
    # Every release of the group is a double album: disc 2 is the album, not a bonus.
    assert find_bonus_disc(_local(BONUS), [_group(_release("double", MAIN, BONUS))]) is None
    # Disc 1 is never a bonus disc.
    assert find_bonus_disc(_local(MAIN), [_group(_release("single", MAIN), _release("deluxe", MAIN, BONUS))]) is None


def test_no_bonus_disc_for_other_songs_two_different_fits_or_two_local_discs():
    group = _group(_release("single", MAIN), _release("deluxe", MAIN, BONUS))
    assert find_bonus_disc(_local([f"Other song {n}" for n in range(1, 7)]), [group]) is None
    other = {**_group(_release("single2", ["A", "B"]), _release("deluxe2", ["A", "B"], BONUS),
                      main_album_key="lanternfish orchard::other album"), "release_group_mbid": "group-2"}
    assert find_bonus_disc(_local(BONUS), [group, other]) is None, "two main albums claim it: nothing is decided"
    assert find_bonus_disc(_local(BONUS[:3], disc=1) + _local(BONUS[3:], disc=2), [group]) is None


def test_the_same_bonus_disc_in_two_editions_is_one_fit():
    group = _group(_release("single", MAIN), _release("deluxe", MAIN, BONUS), _release("reissue", MAIN, BONUS))
    assert find_bonus_disc(_local(BONUS), [group])["release_mbid"] == "deluxe"


def _album(folder, title, tracks, **tags):
    return {"folder": folder, "title": title, "album_artist": "Lanternfish Orchard", "year": tags.get("year"),
            "genres": tags.get("genres") or [],
            "tracks": [{"track_id": index, "path": f"{folder}/{number:02} - {name}.flac", "disc_number": None}
                       for index, (number, name) in enumerate(tracks, tags.get("first_id", 1))]}


def test_the_plan_moves_both_albums_into_subtitled_cd_folders_under_the_main_albums_folder():
    main = _album("Music/Lanternfish Orchard/2008 - Ten Floors Below", "Ten Floors Below",
                  [(1, "Glass Stairwell"), (2, "Lower Ground")], year="2008", genres=["Art Rock"])
    bonus = _album("Music/Lanternfish Orchard/2008 - Nine Nights After", "Nine Nights After",
                   [(1, "Night One"), (2, "Night Two")], first_id=10)
    media = [{"position": 1, "title": None}, {"position": 2, "title": "Nine Nights After"}]
    plan = bonus_disc_plan(main, bonus, media=media, disc_position=2)
    root = "Music/Lanternfish Orchard/2008 - Ten Floors Below"
    assert plan["moves"] == [
        (f"{root}/01 - Glass Stairwell.flac", f"{root}/CD1 - Ten Floors Below/01 - Glass Stairwell.flac"),
        (f"{root}/02 - Lower Ground.flac", f"{root}/CD1 - Ten Floors Below/02 - Lower Ground.flac"),
        ("Music/Lanternfish Orchard/2008 - Nine Nights After/01 - Night One.flac",
         f"{root}/CD2 - Nine Nights After/01 - Night One.flac"),
        ("Music/Lanternfish Orchard/2008 - Nine Nights After/02 - Night Two.flac",
         f"{root}/CD2 - Nine Nights After/02 - Night Two.flac")]
    assert plan["tags"][1] == {"disc_number": "1", "total_discs": "2", "disc_subtitle": "Ten Floors Below"}
    assert plan["tags"][10] == {"album": "Ten Floors Below", "album_artist": "Lanternfish Orchard", "year": "2008",
                                "genre": ["Art Rock"], "disc_number": "2", "total_discs": "2",
                                "disc_subtitle": "Nine Nights After"}


def test_a_main_album_already_in_a_disc_folder_takes_its_subtitle_there_and_names_are_made_safe():
    root = "Music/Lanternfish Orchard/2008 - Ten Floors Below"
    main = _album(f"{root}/CD1", "Ten Floors Below", [(1, "Glass Stairwell")])
    bonus = _album("Music/Lanternfish Orchard/Extras", "Nine Nights: After?", [(1, "Night One")], first_id=10)
    media = [{"position": 1, "title": "The Floors"}, {"position": 2, "title": "Demos"},
             {"position": 3, "title": "Nine Nights: After?"}]
    plan = bonus_disc_plan(main, bonus, media=media, disc_position=3)
    # Both discs carry a subtitle: the main album's bare "CD1" becomes "CD1 - The Floors".
    assert plan["moves"] == [(f"{root}/CD1/01 - Glass Stairwell.flac", f"{root}/CD1 - The Floors/01 - Glass Stairwell.flac"),
                             ("Music/Lanternfish Orchard/Extras/01 - Night One.flac",
                              f"{root}/CD3 - Nine Nights After/01 - Night One.flac")]
    assert plan["tags"][1]["disc_subtitle"] == "The Floors" and plan["tags"][1]["total_discs"] == "3"
    assert plan["tags"][10]["disc_number"] == "3"
