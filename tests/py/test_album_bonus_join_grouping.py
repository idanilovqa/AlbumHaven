"""Albums built from the scan cache keep a bonus-only join (album_bonus_joins): a song the separation pass put on its
main album stays there while its tags still give the bonus album and the main album is still built from its own
songs. The main album keeps its own title and fields, whichever file is read first; a join to a main album no
song gives any more (renamed or gone), or a song whose tags changed, groups by its tags as before."""
from __future__ import annotations

from music_app.services.library import build_albums_from_file_cache


def _entry(folder, album, number, **extra):
    path = f"/vessel-library/{folder}/{number:02d}.flac"
    return path, {"path": path, "mtime": 1.0, "size": 1, "album": album, "album_artist": "Vessel Choir",
                  "artist": "Vessel Choir", "title": f"{album} {number}", "track_number": number,
                  "disc_number": 1, "disc_number_raw": "1", "year": 2020, "duration_seconds": 100, **extra}


def _keys():
    built = {album.name: album.key for album in build_albums_from_file_cache(dict(
        [_entry("Main", "Solenium", 1), _entry("A Bonus", "Solenium Extras", 1)]))}
    return built["Solenium"], built["Solenium Extras"]


def _grouped(cache):
    return {(album.key, album.name): sorted(track.title for track in album.tracks)
            for album in build_albums_from_file_cache(cache)}


def test_a_joined_bonus_song_stays_on_its_main_album_which_keeps_its_own_title():
    main, bonus = _keys()
    joined = {"album_join_bonus_key": bonus, "album_join_main_key": main}
    # The bonus folder sorts first, so its files are read before the main album's.
    cache = dict([_entry("A Bonus", "Solenium Extras", 11, **joined), _entry("A Bonus", "Solenium Extras", 12, **joined),
                  _entry("Main", "Solenium", 1), _entry("Main", "Solenium", 2)])

    assert _grouped(cache) == {(main, "Solenium"): ["Solenium 1", "Solenium 2",
                                                    "Solenium Extras 11", "Solenium Extras 12"]}


def test_a_join_to_a_main_album_no_song_gives_any_more_leaves_the_bonus_album_its_own():
    main, bonus = _keys()
    joined = {"album_join_bonus_key": bonus, "album_join_main_key": main}
    # The main album's songs were retagged: they give another album now.
    cache = dict([_entry("A Bonus", "Solenium Extras", 11, **joined),
                  _entry("Main", "Solenium (Remaster)", 1), _entry("Main", "Solenium (Remaster)", 2)])

    grouped = _grouped(cache)

    assert grouped[(bonus, "Solenium Extras")] == ["Solenium Extras 11"]
    assert main not in {key for key, _name in grouped}


def test_a_joined_song_whose_tags_changed_groups_by_its_tags():
    main, bonus = _keys()
    joined = {"album_join_bonus_key": bonus, "album_join_main_key": main}
    cache = dict([_entry("A Bonus", "Lantern Field", 11, **joined), _entry("Main", "Solenium", 1)])

    grouped = _grouped(cache)

    assert grouped[(main, "Solenium")] == ["Solenium 1"]
    assert [titles for (_key, name), titles in grouped.items() if name == "Lantern Field"] == [["Lantern Field 11"]]
