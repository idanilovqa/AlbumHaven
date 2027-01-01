"""An album tag that holds only the beginning of its release's title: the release is certain, and its whole title is taken.
Every name is invented; nothing calls MusicBrainz."""
from __future__ import annotations

import pytest

from music_app.services.musicbrainz_release_identity import certainty_marker, cut_off_title, resolve_album_releases
from tests.py.test_musicbrainz_untagged_folders import HARBOUR, MusicBrainz, _songs

WHOLE = "A Lantern for Orina: Commemorating the Harbour Years"
CUT = "A Lantern for Orina - Commemor"


@pytest.mark.parametrize("tag, released, cut", [
    (CUT, WHOLE, True),
    ("A Lantern for...", WHOLE, True),
    ("A Lantern for\u2026", WHOLE, True),
    (WHOLE, WHOLE, False),
    ("A Lantern for Orina", WHOLE, False),  # whole by itself: a short title of another album
    ("A Lantern for Orina - Comme", WHOLE, False),  # shorter than any tag's limit
    ("Harbour Years Commemorating Li", "Harbour Years Commemorating Li", False),
    ("Harbour Years of the Vela Coas", "Harbour Years of the Vela Coas Live", False),  # ends with a word
    ("Harbour...", "Lantern Harbour", False),
    ("...", WHOLE, False), ("", WHOLE, False), (CUT, None, False)])
def test_a_tag_is_cut_off_inside_a_word_at_its_limit_or_at_an_ellipsis(tag, released, cut):
    assert len(CUT) == 30 and cut_off_title(tag, released) is cut


def _decided(title, *, held=len(HARBOUR) - 1):
    musicbrainz = MusicBrainz()
    musicbrainz.add(WHOLE, "Amberline", _songs(HARBOUR))
    tracks = [{"id": place, "title": song, "duration_seconds": seconds, "disc_number": 1, "track_number": place}
              for place, (song, seconds) in enumerate(_songs(HARBOUR)[:held], start=1)]
    outcome = resolve_album_releases({"local_name": "Amberline", "artist_mbid": None, "albums": [
        {"id": 1, "title": title, "year": 2026, "tracks": tracks}]}, client=musicbrainz.client())
    [result] = outcome["albums"]
    return result


def test_a_cut_off_title_is_certain_though_the_last_song_is_missing_and_a_whole_title_is_not():
    cut, whole = _decided(CUT), _decided(WHOLE)
    assert (cut["state"], whole["state"]) == ("release", "release")
    assert "title_cut_off" in cut["signals"] and "incomplete" in cut["signals"]
    assert certainty_marker(cut["state"], cut["signals"]) == (None, None)
    assert "title_cut_off" not in whole["signals"]
    assert certainty_marker(whole["state"], whole["signals"]) == ("cautious", ["incomplete"])


def test_a_cut_off_title_proves_nothing_beside_other_lengths_or_only_part_of_the_songs():
    agreed = {"title_cut_off", "incomplete", "track_list", "track_count", "durations"}
    assert certainty_marker("release", agreed) == (None, None)
    for missing in ("track_list", "track_count", "durations"):
        assert certainty_marker("release", agreed - {missing}) == ("cautious", ["incomplete"])
    assert certainty_marker("release", agreed | {"partial_copy"}) == ("cautious", ["partial_copy"])


def test_the_whole_title_of_a_cut_off_tag_is_taken_by_itself():
    from music_app.services.musicbrainz_correction_kinds import compare_album

    songs = _songs(HARBOUR)
    album = {"title": CUT, "artist_name": "Amberline", "release_title": WHOLE, "release_credit": "Amberline",
             "release_credit_parts": [{"name": "Amberline"}], "pairing": {"match_quality": "order_exact", "pairing": {}},
             "media": [{"position": 1, "tracks": [{"position": place, "title": song, "length": seconds * 1000}
                                                  for place, (song, seconds) in enumerate(songs, start=1)]}],
             "tracks": [{"disc_number": 1, "track_number": place, "title": song, "artist": "Amberline",
                         "duration_seconds": seconds} for place, (song, seconds) in enumerate(songs[:-1], start=1)]}
    assert [(row["field"], row["proposed_value"], row["mode"]) for row in compare_album(album)["rows"]] == [
        ("album", WHOLE, "auto")]
