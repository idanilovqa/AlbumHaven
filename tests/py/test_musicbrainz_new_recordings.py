"""An album recorded anew is a release of its own year, never mixed up with its first version. Every name is invented;
nothing calls MusicBrainz."""
from __future__ import annotations

import pytest

from music_app.services.musicbrainz_original_year import album_years, new_recording_years
from music_app.services.musicbrainz_release_identity import (
    _complete,
    closest_edition,
    preferred_release,
    release_group_edition_rows,
)
from tests.py.test_musicbrainz_closest_edition import SONGS

GROUP, TITLE = "group", "Lantern Harbour"
LONGER = [(title, seconds + 20) for title, seconds in SONGS]


def _edition(mbid, date, songs=SONGS, *, take="first", note=None, song_note=None, title=TITLE):
    return {"id": mbid, "date": date, "title": title, "disambiguation": note, "media": [{"position": 1, "tracks": [
        {"position": place, "title": song, "length": seconds and seconds * 1000, "recording_id": f"{take}-{place}",
         **({"recording_note": song_note} if song_note else {})} for place, (song, seconds) in enumerate(songs, 1)]}]}


FIRST = _edition("first", "1982")
AGAIN = _edition("again", "1994", LONGER, take="again", note="re-recorded")


def _years(*editions, group_title=TITLE):
    return new_recording_years(editions, group_title)


@pytest.mark.parametrize("said", [
    {"note": "1993 re-recording"}, {"note": "rerecorded 1993"}, {"note": "new recording from 1993"},
    {"note": "перезапись 1993"}, {"note": "новая версия (1993)"}, {"song_note": "1993 remake"},
    {"title": "Lantern Harbour (Re-Recorded 1993)"}, {"title": "Lantern Harbour Revisited 1993"}])
def test_a_note_or_title_naming_a_new_recording_gives_that_editions_year(said):
    assert _years(FIRST, _edition("again", "1996", LONGER, take="again", **said)) == {"again": 1993}


def test_without_a_year_in_the_note_it_is_the_first_edition_so_named_with_those_recordings():
    reissue = {**AGAIN, "id": "reissue", "date": "2008"}
    assert _years(FIRST, reissue, AGAIN) == {"again": 1994, "reissue": 1994}
    assert _years(FIRST, {**AGAIN, "date": None}) == {}
    silent = _edition("silent", "2008", LONGER, take="again")
    assert _years(FIRST, silent, AGAIN) == {"again": 1994, "silent": 1994}


@pytest.mark.parametrize("said", [
    {}, {"note": "2011 remaster"}, {"note": "remix"}, {"note": "deluxe edition"}, {"note": "live"},
    {"note": "re-recorded bass and drums"}, {"note": "with re-recorded bonus tracks"}, {"note": "not the re-recording"},
    {"note": "partially re-recorded"}])
def test_other_lengths_a_remaster_or_a_partly_new_recording_prove_nothing(said):
    assert _years(FIRST, _edition("again", "1994", LONGER, take="again", **said)) == {}


def test_a_word_of_the_albums_own_title_or_a_note_on_a_few_songs_is_none():
    title = "Lantern Harbour Revisited"
    assert _years(_edition("first", "1982", title=title), _edition("cd", "1990", take="cd", title=title),
                  group_title=title) == {}
    few = _edition("few", "1994", LONGER, take="again")
    for song in few["media"][0]["tracks"][:3]:
        song["recording_note"] = "1994 re-recording"
    assert _years(FIRST, few) == {}


def test_an_edition_lasting_song_for_song_as_the_first_one_is_that_recording_whatever_its_note_says():
    assert _years(FIRST, {**AGAIN, "media": _edition("x", None, take="again")["media"]}) == {}
    # One song as long as before is no proof against the note.
    assert _years(FIRST, {**AGAIN, "media": _edition("x", None, [*LONGER[:-1], SONGS[-1]], take="again")["media"]}) \
        == {"again": 1994}


def test_beside_a_demo_of_that_title_the_album_has_its_own_first_year():
    demo = _edition("demo", "1982", SONGS[:4], take="demo", note="1982 demo")
    album, reissue = _edition("album", "1984"), _edition("reissue", "2001")
    assert _years(demo, album, reissue) == {"album": 1984, "reissue": 1984}
    # An edition of the demo's own recordings, or a demo that came later, changes nothing.
    assert _years({**demo, "media": _edition("x", None, SONGS[:4])["media"]}, album) == {}
    assert _years({**demo, "date": "1999"}, album) == {}


def test_the_stored_year_of_a_new_recording_is_the_albums_original_year():
    [first, again] = release_group_edition_rows([FIRST, AGAIN], TITLE)
    assert "new_recording_year" not in first and again["new_recording_year"] == 1994
    group = {"first_release_date": "1982-05", "title": TITLE}
    release = {"title": TITLE, "date": "2008", "new_recording_year": 1994}
    assert album_years(group, release, album_title=TITLE) == (1994, None, None)
    assert album_years(group, {**release, "disambiguation": "2010 remix"}, album_title=TITLE) == (1994, 2010, "remix")
    assert album_years(group, {**release, "new_recording_year": 1980}, album_title=TITLE) == (1982, None, None)


# The recording the files hold ---------------------------------------------------------------------------------------

def _album(songs=SONGS, year=None, folder=None):
    return {"id": 7, "title": TITLE, "year": year, "tracks": [
        {"id": place, "title": title, "track_number": place, "disc_number": 1, "duration_seconds": seconds,
         **({"folder": folder} if folder else {})} for place, (title, seconds) in enumerate(songs, 1)]}


class _Mirror:
    asking, refused = None, ()

    def __init__(self, *editions):
        self.editions = {edition["id"]: edition for edition in editions}

    def call(self, method, *args, **_kwargs):
        if method == "lookup_release_group":
            return {"release_group": {"id": GROUP, "title": TITLE, "first_release_date": "1982"}}
        if method == "release_group_editions":
            return {"classification": "complete", "releases": list(self.editions.values())}
        if method == "lookup_release_tracklist":
            return {"release": self.editions[args[0]]}
        return None


def _decided(album, *editions, found=FIRST):
    result = {"local_album_id": 7, "local_title": TITLE, "state": "release", "release_group_mbid": GROUP,
              "release_mbid": found["id"], "disc_position": None, "title_agreement": "exact", "diagnostic": None,
              "signals": ["durations", "track_count", "track_list"]}
    [decided] = _complete([album], [result], _Mirror(*editions), {})["albums"]
    return decided["state"], decided["release_mbid"], decided.get("recordings_tied", False)


@pytest.mark.parametrize("found", [FIRST, AGAIN])
def test_song_lengths_decide_which_recording_the_files_are(found):
    assert _decided(_album(SONGS, 1994), FIRST, AGAIN, found=found) == ("release", "first", False)
    assert _decided(_album(LONGER, 1982), FIRST, AGAIN, found=found) == ("release", "again", False)


NEAR = _edition("again", "1994", [(title, seconds + 1) for title, seconds in SONGS[:-1]] + [("Last Ferry", 257)],
                take="again", note="re-recorded")
BETWEEN = [(title, seconds) for title, seconds in SONGS[:-1]] + [("Last Ferry", 253.5)]


@pytest.mark.parametrize("found", [FIRST, NEAR])
def test_where_lengths_tell_nothing_the_year_of_the_tag_or_folder_decides_and_a_tie_waits(found):
    def decided(**album):
        return _decided(_album(BETWEEN, **album), FIRST, NEAR, found=found)

    assert decided(year=1994) == ("release", "again", False)
    assert decided(year=1982) == ("release", "first", False)
    assert decided(folder="Band/1994 - Lantern Harbour") == ("release", "again", False)
    assert decided(folder="Band/Lantern Harbour (1982)") == ("release", "first", False)
    assert decided(year=2010, folder="Band/1994 - Lantern Harbour") == ("release", "again", False)
    # No year, or one a reissue of either may have.
    assert decided() == ("release_group", None, True)
    assert decided(year=2010) == ("release_group", None, True)


def test_a_group_without_a_new_recording_is_decided_as_before():
    reissue = _edition("reissue", "1994")
    assert _decided(_album(year=2010), FIRST, reissue) == ("release", "first", False)
    assert preferred_release(_album(), reissue, [FIRST, reissue], (), 1982)["id"] == "first"


def test_part_of_a_new_recording_is_closest_to_it_not_to_the_first_version():
    years = _years(FIRST, AGAIN)
    part = _album(LONGER[:4] + [("Pier Demo", 100)])
    assert closest_edition(part, [FIRST, AGAIN], 1982, new_years=years)["id"] == "again"
    assert closest_edition(_album(SONGS[:4]), [FIRST, AGAIN], 1982, new_years=years)["id"] == "first"
