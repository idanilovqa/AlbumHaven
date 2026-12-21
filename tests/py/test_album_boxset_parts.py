"""The plan that makes a box held as several local albums one album (album grouping).

The release matcher decides the parts (boxset_part_of_local_albums, with each part's first disc); the plan puts
every part's discs in subtitled disc folders of the main part, the part holding the lowest disc.
"""
from __future__ import annotations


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
