"""A boxset held as several local albums (album grouping).

A release of three or more media is a box when two or more of the same artist's local albums each agree, disc
by disc, with one run of its media in order (CD 1–2, CD 3–4, ...). An album that agrees with several runs, or a
run claimed by two albums, takes no part. The main album is the part holding the lowest disc.
"""
from __future__ import annotations

from music_app.services.album_bonus_discs import find_boxset_parts

_WORDS = ["Harbour", "Lantern", "Meadow", "Quarry", "Thistle", "Orchard", "Glacier", "Furnace", "Willow", "Copper",
          "Saffron", "Juniper", "Basalt", "Heron", "Marble", "Cinder", "Falcon", "Pebble", "Ember", "Tundra",
          "Velvet", "Bramble", "Comet", "Driftwood"]
DISCS = [[f"{_WORDS[disc * 4 + song]} Song" for song in range(4)] for disc in range(6)]


def _album(key, *discs):
    return {"album_key": key, "tracks": [
        {"title": title, "track_number": number, "disc_number": index, "duration_seconds": 200}
        for index, titles in enumerate(discs, 1) for number, title in enumerate(titles, 1)]}


def _release(mbid, media):
    return {"release_mbid": mbid, "tracks": {f"{medium}:{position}": [f"rec-{medium}-{position}", title]
                                             for medium, titles in enumerate(media, 1)
                                             for position, title in enumerate(titles, 1)}}


def _group(*releases):
    return {"release_group_mbid": "box-group", "releases": list(releases)}


def test_three_albums_of_two_discs_are_the_parts_of_a_six_disc_box():
    albums = [_album("act::live three", DISCS[4], DISCS[5]), _album("act::live one", DISCS[0], DISCS[1]),
              _album("act::live two", DISCS[2], DISCS[3])]
    assert find_boxset_parts(albums, [_group(_release("box", DISCS))]) == {
        "release_group_mbid": "box-group", "release_mbid": "box", "main_album_key": "act::live one",
        "parts": [{"album_key": "act::live one", "first_disc": 1, "last_disc": 2},
                  {"album_key": "act::live two", "first_disc": 3, "last_disc": 4},
                  {"album_key": "act::live three", "first_disc": 5, "last_disc": 6}]}


def test_the_main_album_is_the_part_with_the_lowest_disc_even_without_disc_one():
    albums = [_album("act::live three", DISCS[4], DISCS[5]), _album("act::live two", DISCS[2], DISCS[3])]
    found = find_boxset_parts(albums, [_group(_release("box", DISCS))])
    assert found["main_album_key"] == "act::live two"
    assert [part["first_disc"] for part in found["parts"]] == [3, 5]


def test_one_fitting_album_is_no_box():
    albums = [_album("act::live one", DISCS[0], DISCS[1]), _album("act::other", ["Elsewhere"] * 4)]
    assert find_boxset_parts(albums, [_group(_release("box", DISCS))]) is None


def test_a_release_of_two_media_is_no_box():
    albums = [_album("act::one", DISCS[0]), _album("act::two", DISCS[1])]
    assert find_boxset_parts(albums, [_group(_release("double", DISCS[:2]))]) is None


def test_a_run_claimed_by_two_albums_takes_no_part():
    albums = [_album("act::live one", DISCS[0], DISCS[1]), _album("act::live one copy", DISCS[0], DISCS[1]),
              _album("act::live two", DISCS[2], DISCS[3]), _album("act::live three", DISCS[4], DISCS[5])]
    found = find_boxset_parts(albums, [_group(_release("box", DISCS))])
    assert [part["album_key"] for part in found["parts"]] == ["act::live two", "act::live three"]


def test_an_album_fitting_two_runs_takes_no_part():
    repeated = [DISCS[0], DISCS[1], DISCS[0], DISCS[1], DISCS[4], DISCS[5]]
    albums = [_album("act::live one", DISCS[0], DISCS[1]), _album("act::live two", DISCS[4], DISCS[5]),
              _album("act::live three", DISCS[2], DISCS[3])]
    found = find_boxset_parts(albums, [_group(_release("box", repeated))])
    assert found is None, "only one album fits one run of this box"


def test_editions_with_the_same_parts_are_one_box_and_the_first_with_most_parts_wins():
    albums = [_album("act::live one", DISCS[0], DISCS[1]), _album("act::live two", DISCS[2], DISCS[3])]
    found = find_boxset_parts(albums, [_group(_release("box-a", DISCS[:4]), _release("box-b", DISCS))])
    assert found["release_mbid"] == "box-a"
    assert len(found["parts"]) == 2


def _part(folder, title, first_disc, discs, *, first_id):
    tracks, track_id = [], first_id
    for disc, names in enumerate(discs, 1):
        for number, name in enumerate(names, 1):
            tracks.append({"track_id": track_id, "path": f"{folder}/CD{disc}/{number:02d} - {name}.flac",
                           "disc_number": disc, "track_number": number})
            track_id += 1
    return {"folder": folder, "title": title, "first_disc": first_disc, "tracks": tracks}


def test_the_box_plan_puts_every_part_in_subtitled_disc_folders_of_the_main_part_with_the_box_tags():
    from music_app.services.album_bonus_discs import boxset_plan

    one = _part("Music/Act/Live At The Harbour", "Live At The Harbour", 1, [["Harbour Song"], ["Lantern Song"]],
                first_id=1)
    two = _part("Music/Act/Live At The Quarry", "Live At The Quarry", 3, [["Quarry Song"], ["Thistle Song"]],
                first_id=10)
    media = [{"position": 1, "title": "Harbour Night"}, {"position": 2, "title": None},
             {"position": 3, "title": "Quarry Night"}, {"position": 4, "title": ""}]
    plan = boxset_plan([two, one], media=media, box_title="Four Nights", album_artist="Act")
    root = "Music/Act/Live At The Harbour"
    assert plan["moves"] == [
        (f"{root}/CD1/01 - Harbour Song.flac", f"{root}/CD1 - Harbour Night/01 - Harbour Song.flac"),
        (f"{root}/CD2/01 - Lantern Song.flac", f"{root}/CD2 - Live At The Harbour/01 - Lantern Song.flac"),
        ("Music/Act/Live At The Quarry/CD1/01 - Quarry Song.flac", f"{root}/CD3 - Quarry Night/01 - Quarry Song.flac"),
        ("Music/Act/Live At The Quarry/CD2/01 - Thistle Song.flac",
         f"{root}/CD4 - Live At The Quarry/01 - Thistle Song.flac")]
    assert plan["tags"][1] == {"album": "Four Nights", "album_artist": "Act", "disc_number": "1", "total_discs": "4",
                               "disc_subtitle": "Harbour Night"}
    assert plan["tags"][11] == {"album": "Four Nights", "album_artist": "Act", "disc_number": "4",
                                "total_discs": "4", "disc_subtitle": "Live At The Quarry"}
