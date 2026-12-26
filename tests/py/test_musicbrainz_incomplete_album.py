"""An incomplete album: a folder holding a few tracks of a longer release, each in its own place
with its length and its title's words. Such files decide the release and mark the album incomplete;
one file only when it is not the album's title song (matcher 12). Nothing calls MusicBrainz."""
from __future__ import annotations

from music_app.services.musicbrainz_evidence import album_level, album_signals
from music_app.services.musicbrainz_release_identity import _decision

REMOTE = [("Ada’s Answering Machine Message (live)", 48), ("Low Tide (intro) (live)", 132),
          ("Glass Lantern (live)", 464), *[(f"Song {number}", 200 + number) for number in range(16)]]


def _album(songs, numbers=None):
    return {"id": 7, "title": "Harbour Lights", "year": 2001, "tracks": [
        {"title": title, "duration_seconds": seconds, "disc_number": None, "track_number": number}
        for number, (title, seconds) in zip(numbers or range(1, len(songs) + 1), songs)]}


def _remote():
    return {"first_release_date": "2001",
            "tracks": [{"title": title, "length": seconds * 1000} for title, seconds in REMOTE]}


LOCAL = [("Adas Answering Machine", 47), ("Intro - Low Tide", 132), ("Glass Lantern", 464)]


def test_a_few_files_each_in_its_place_with_its_length_and_words_mark_an_incomplete_album():
    signals = album_signals(_album(LOCAL), _remote())
    assert {"incomplete", "track_list", "durations"} <= signals and "tracks_differ" not in signals
    assert album_level("exact", signals) == "strong"


def test_an_incomplete_album_with_its_title_decides_the_release_and_keeps_the_mark():
    signals = album_signals(_album(LOCAL), _remote())
    evidence = {"title": "exact", "group": {"id": "group"}, "release_id": "release", "signals": signals,
                "level": album_level("exact", signals), "disc": None}
    result = _decision(_album(LOCAL), evidence)
    assert (result["state"], result["release_mbid"]) == ("release", "release")
    assert "incomplete" in result["signals"]


def test_one_file_in_its_place_marks_an_incomplete_album_unless_it_is_the_title_song():
    assert "incomplete" in album_signals(_album(LOCAL[:1]), _remote())
    title_song = {**_album(LOCAL[:1]), "title": "Adas Answering Machine"}
    signals = album_signals(title_song, _remote())
    assert "incomplete" not in signals and "tracks_differ" in signals


def test_a_file_off_its_length_or_out_of_its_place_is_no_incomplete_album():
    off = [LOCAL[0], ("Intro - Low Tide", 150), LOCAL[2]]
    assert "incomplete" not in album_signals(_album(off), _remote())
    assert "incomplete" not in album_signals(_album(LOCAL, numbers=[1, 3, 2]), _remote())


def test_a_file_whose_words_the_release_title_lacks_is_no_incomplete_album():
    other = [LOCAL[0], ("Quiet Harbour", 132), LOCAL[2]]
    assert "incomplete" not in album_signals(_album(other), _remote())


def test_tracks_alone_never_decide_an_incomplete_album():
    assert album_level("tracks", album_signals(_album(LOCAL), _remote())) is None
