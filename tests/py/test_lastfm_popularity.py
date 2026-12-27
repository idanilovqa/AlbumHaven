"""Popularity from Last.fm's numbers: copies of one recording show the same plays, a title several recordings share
is divided by what is known, and the score is a fixed curve."""
from __future__ import annotations

from dataclasses import replace

import pytest

from music_app.services.scrobble_matching import LocalSong, title_key
from music_app.services.lastfm_popularity import SCORE_REFERENCE, Move, Plays, moved_albums, score, track_plays


def _song(song_id, album_id, album, title, length=240.0, number=1):
    return LocalSong(song_id, album_id, ("Artist",), title, album, 1, number, length)


def _items(**plays):
    return {title_key(title): (count, None) for title, count in plays.items()}


def test_copies_of_one_recording_all_show_the_songs_plays():
    songs = [_song(1, 10, "First", "Harbour"), _song(2, 20, "Collected", "Harbour"), _song(3, 10, "First", "Tide", number=2)]
    found = track_plays(songs, _items(Harbour=900, Tide=40, Unheard=5), {}, {})
    assert found == {1: Plays(900), 2: Plays(900), 3: Plays(40)}


def test_a_title_of_several_recordings_is_divided_by_the_listeners_own_plays():
    songs = [_song(1, 10, "First", "Harbour"), _song(2, 20, "Live in Town", "Harbour", 410.0)]
    found = track_plays(songs, _items(Harbour=1000), {"first": 5}, {1: 30, 2: 10})
    assert found == {1: Plays(750, estimated=True), 2: Plays(250, estimated=True)}


def test_an_albums_labelled_bonus_disc_takes_no_part_of_the_songs_plays():
    songs = [_song(1, 10, "First", "Harbour"),
             replace(_song(2, 10, "First", "Harbour", 410.0), folder="CD2 (instrumental)")]
    assert track_plays(songs, _items(Harbour=1000), {}, {}) == {1: Plays(1000)}


def test_without_own_plays_the_albums_plays_divide_it_and_equal_parts_are_the_last_resort():
    songs = [_song(1, 10, "First", "Harbour"), _song(2, 20, "Later", "Harbour", 410.0)]
    by_album = track_plays(songs, _items(Harbour=1000), {"first": 900, "later": 100}, {})
    assert (by_album[1].plays, by_album[2].plays) == (900, 100)
    equal = track_plays(songs, _items(Harbour=1001), {}, {})
    assert sorted((equal[1].plays, equal[2].plays)) == [500, 501] and equal[1].estimated


def test_a_song_nothing_on_the_page_names_stays_unknown():
    assert track_plays([_song(1, 10, "First", "Harbour")], _items(Tide=7), {}, {}) == {}


@pytest.mark.parametrize("kind", ["artist", "album", "track"])
def test_the_score_runs_from_0_to_100_on_a_fixed_curve(kind):
    reference = SCORE_REFERENCE[kind]
    assert [score(kind, plays) for plays in (0, reference, reference * 10)] == [0, 100, 100]
    assert 0 < score(kind, 1000) < score(kind, 100_000) < 100


def test_a_title_moves_to_its_one_other_owner_and_copies_of_it_count_once():
    titles = {1: "together", 2: "together", 3: "alone", 4: "unlisted"}
    moved = moved_albums(7, titles, {1: 8, 2: 8, 3: 7, 4: 8}, {"together": 300, "alone": 600})
    assert moved == {1: Move(8, 300, counted=True), 2: Move(8, 300, counted=False)}


@pytest.mark.parametrize("owners", [{1: 7, 2: 8}, {1: 8, 2: 9}], ids=["both artists have it", "two others have it"])
def test_a_title_with_more_than_one_owner_stays_where_last_fm_lists_it(owners):
    assert moved_albums(7, {1: "live", 2: "live"}, owners, {"live": 300}) == {}


def test_an_album_without_an_artist_moves_nothing():
    assert moved_albums(7, {1: "live"}, {1: None}, {"live": 300}) == {}
