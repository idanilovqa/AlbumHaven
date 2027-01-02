"""What a look-up by sound suggests, from the recordings it named. Names invented."""
from __future__ import annotations

import pytest

from music_app.services.sound_suggestions import suggest_release_group, suggest_tags

ALBUM, OTHER, LIVE = "group-album", "group-other", "group-live"


def _group(mbid, title="Harbour Glass", kind="Album", *secondary):
    return {"id": mbid, "title": title, "type": kind, "secondary_types": list(secondary)}


def _recording(title="Lantern Tide", length=241_000, artist="Mirefold", *groups):
    return {"id": f"{title}-{length}", "title": title, "length": length, "artist_mbids": [f"mbid-{artist}"],
            "artist_names": [artist], "release_groups": list(groups)}


def _track(**tags):
    return {"title": "", "artist": "", "album": "", "year": "", "seconds": 240, **tags}


def _changes(track, *recordings):
    result, changes = suggest_tags(track, recordings)
    # Never certain, whatever the score: only a change of capitals alone asks nobody.
    assert all(change["state"] == ("certain" if str(change["current_value"]).casefold()
                                   == str(change["proposed_value"]).casefold() else "review") for change in changes)
    return result, {change["field"]: change["proposed_value"] for change in changes}


def test_a_song_without_tags_takes_the_one_song_named():
    assert _changes(_track(title="Track 07"), _recording("Lantern Tide", 241_000, "Mirefold", _group(ALBUM))) == (
        "suggested", {"title": "Lantern Tide", "artist": "Mirefold", "album": "Harbour Glass"})


def test_tags_that_agree_need_nothing():
    track = _track(title="Lantern Tide", artist="Mirefold", album="My own mix")
    assert _changes(track, _recording("Lantern Tide", 241_000, "Mirefold", _group(ALBUM))) == ("nothing_new", {})


def test_a_title_in_other_capitals_applies_while_what_else_the_sound_found_waits():
    result, changes = suggest_tags(_track(title="lantern tide"), [_recording()])
    assert result == "suggested" and {change["field"]: (change["proposed_value"], change["state"]) for change in changes} \
        == {"title": ("Lantern Tide", "certain"), "artist": ("Mirefold", "review")}


def test_an_artist_named_among_others_stays():
    assert _changes(_track(title="Lantern Tide", artist="Mirefold feat. Osk", album="x"), _recording()) == (
        "nothing_new", {})


def test_several_different_songs_suggest_nothing_unless_the_title_tag_names_one():
    found = _recording(), _recording("Cold Ferry", 239_000, "Osk")
    assert _changes(_track(title="Track 07"), *found) == ("several_songs", {})
    assert _changes(_track(title="Cold Ferry"), *found) == ("suggested", {"artist": "Osk"})


def test_one_song_spelled_two_ways_is_one_song_and_keeps_its_title():
    result, changes = _changes(_track(title="Track 07"), _recording(), _recording("Lantern  tide", 240_500))
    assert result == "suggested" and changes == {"artist": "Mirefold"}


@pytest.mark.parametrize("length", [None, 200_000, 290_000])
def test_a_recording_of_another_length_is_not_the_song(length):
    assert _changes(_track(title="Track 07"), _recording(length=length)) == ("not_found", {})


def test_an_album_is_filled_in_only_where_there_is_one():
    two = _recording("Lantern Tide", 241_000, "Mirefold", _group(ALBUM), _group(OTHER, "Second Harbour"))
    live = _recording("Lantern Tide", 241_000, "Mirefold", _group(LIVE, "Pier Night", "Album", "Live"))
    single = _recording("Lantern Tide", 241_000, "Mirefold", _group(OTHER, "Lantern Tide", "Single"))
    track = _track(title="Lantern Tide", artist="Mirefold")
    assert [_changes(track, found) for found in (two, live, single)] == [
        ("nothing_new", {}), ("nothing_new", {}), ("suggested", {"album": "Lantern Tide"})]


def _songs(*groups_of_each):
    """One song each: the groups it is on, () where nothing was named, None where it was not asked."""
    return [{"title": f"Song {number}", "seconds": 200, "recordings": None if groups is None else [
        _recording(f"Song {number}", 201_000, "Mirefold", *map(_group, groups))] if groups else []}
        for number, groups in enumerate(groups_of_each, start=1)]


def _found(*groups_of_each, album=None):
    told = suggest_release_group(album or {"title": "Unnamed", "folder": "x", "release_group_mbid": None},
                                 _songs(*groups_of_each))
    return told["result"], told["release_group_mbid"], told["agreeing"], told["asked"], told["songs"]


@pytest.mark.parametrize("songs, found", [
    # At least two songs and at least half of them.
    (([ALBUM], [ALBUM], [], []), ("suggested", ALBUM, 2, 4, 4)),
    (([ALBUM], [ALBUM], [], [], []), ("several_releases", None, 0, 5, 5)),
    (([ALBUM], []), ("several_releases", None, 0, 2, 2)),
    # No other release group has as many.
    (([ALBUM, OTHER], [ALBUM, OTHER]), ("several_releases", None, 0, 2, 2)),
    (([ALBUM, OTHER], [ALBUM, OTHER], [ALBUM]), ("suggested", ALBUM, 3, 3, 3)),
    (([], [], []), ("not_found", None, 0, 3, 3)),
    # Settled early, unless a song asked is on another release.
    (([ALBUM], [ALBUM], None, None), ("suggested", ALBUM, 2, 2, 4)),
    (([ALBUM], None, None, None), ("asking", None, 0, 1, 4)),
    (([ALBUM], [ALBUM], [OTHER], None), ("asking", None, 2, 3, 4)),
    (([ALBUM], [ALBUM], [OTHER], [ALBUM]), ("suggested", ALBUM, 3, 4, 4)),
])
def test_an_album_is_the_release_group_its_songs_are_on(songs, found):
    assert _found(*songs) == found


def test_the_release_group_an_album_has_already_is_no_suggestion():
    album = {"title": "Unnamed", "folder": "x", "release_group_mbid": ALBUM}
    assert _found([ALBUM], [ALBUM], album=album)[:2] == ("nothing_new", None)


@pytest.mark.parametrize("album, title, length, result", [
    ({"title": "Harbour Glass", "folder": "x"}, "Whole side", 201_000, "suggested"),
    ({"title": "Unnamed", "folder": "Harbour Glass"}, "Whole side", 201_000, "suggested"),
    ({"title": "Unnamed", "folder": "x"}, "Lantern Tide", 201_000, "suggested"),
    ({"title": "Unnamed", "folder": "x"}, "Whole side", 201_000, "not_found"),
    ({"title": "Harbour Glass", "folder": "x"}, "Lantern Tide", 208_000, "not_found"),
])
def test_an_album_of_one_song_needs_its_length_and_a_name_too(album, title, length, result):
    song = {"title": title, "seconds": 200, "recordings": [_recording("Lantern Tide", length, "Mirefold", _group(ALBUM))]}
    assert suggest_release_group(album, [song])["result"] == result
