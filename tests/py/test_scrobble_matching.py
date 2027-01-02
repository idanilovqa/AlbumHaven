"""One Last.fm play or love belongs to one local song, or to none."""
from __future__ import annotations

import random
from dataclasses import replace

import pytest

from music_app.services.audio_fingerprint import same_recording
from music_app.services.scrobble_matching import LocalSong, Match, Play, PlayMatcher, SongPlays, album_key, artist_key, title_key

T = 1_700_000_000


def _album(first_id, album_id, album, titles, *, artist="Artist", durations=None):
    return [LocalSong(first_id + index, album_id, (artist,), title, album, 1, index + 1,
                      (durations or {}).get(index + 1, 240.0)) for index, title in enumerate(titles)]


FIRST = _album(1, 10, "First", ["Overture", "Second Song", "Third Song"])
# Another song of the same title: a different length.
OTHER = _album(11, 20, "Other", ["Overture", "Road", "River"], durations={1: 410.0})
# One title opens and closes this album as two songs of different length.
FRAMED = _album(21, 30, "Framed", ["Frame", "Middle", "Late", "Frame"], durations={1: 180.0, 4: 540.0})


def _match(songs, *plays):
    return PlayMatcher(songs).match_plays([Play(*play) for play in plays])


def test_the_album_name_places_a_title_several_albums_share():
    first, other = _match(FIRST + OTHER, (T, "Artist", "Overture", "First"), (T + 9000, "Artist", "Overture", "Other"))
    assert (first.song_id, first.evidence) == (1, "album")
    assert (other.song_id, other.evidence) == (11, "album")


def test_a_shared_title_without_any_evidence_names_no_song():
    [match] = _match(FIRST + OTHER, (T, "Artist", "Overture"))
    assert (match.song_id, match.album_id, match.evidence) == (None, None, "ambiguous")
    assert match.candidates == (1, 11)


def _placed(song_id, plays):
    return [Match("album", song_id)] * plays


def test_undecided_plays_follow_how_often_each_albums_other_songs_are_played():
    # First's other songs: 30 and 10 plays, 20 each on average. Other's: 5 and 5.
    matches = _placed(2, 30) + _placed(3, 10) + _placed(12, 5) + _placed(13, 5)
    counts = PlayMatcher(FIRST + OTHER).count_plays(matches + [Match("ambiguous", None, None, (1, 11))] * 10)

    assert (counts[1], counts[11]) == (SongPlays(0, 8), SongPlays(0, 2))
    assert sum(song.total for song in counts.values()) == 60


def test_an_estimate_is_added_to_the_plays_the_history_places():
    counts = PlayMatcher(FIRST + OTHER).count_plays(
        _placed(1, 3) + _placed(2, 4) + [Match("ambiguous", None, None, (1, 11))] * 2)
    assert counts[1] == SongPlays(3, 2)
    assert 11 not in counts or counts[11].total == 0


def test_a_title_used_twice_on_one_album_follows_its_placed_plays_or_is_halved():
    undecided = [Match("ambiguous", None, 30, (21, 24))] * 9
    guided = PlayMatcher(FRAMED).count_plays(_placed(21, 2) + _placed(24, 1) + undecided)
    assert (guided[21], guided[24]) == (SongPlays(2, 6), SongPlays(1, 3))
    even = PlayMatcher(FRAMED).count_plays(undecided)
    assert sorted((even[21].estimated, even[24].estimated)) == [4, 5]


@pytest.mark.parametrize("plays", [1, 2, 7, 100])
def test_estimated_shares_always_add_up_to_the_real_plays(plays):
    third = _album(41, 40, "Third", ["Overture", "Last"], durations={1: 95.0})
    counts = PlayMatcher(FIRST + OTHER + third).count_plays(
        _placed(2, 3) + _placed(12, 2) + _placed(42, 1) + [Match("ambiguous", None, None, (1, 11, 41))] * plays)
    assert sum(song.estimated for song in counts.values()) == plays


def test_plays_from_an_album_not_in_the_library_are_not_divided():
    assert PlayMatcher(FIRST).count_plays([Match("other_album", None, None, (1,)), Match("not_in_library")]) == {}


def test_the_artists_only_song_of_a_title_is_the_one_played_whatever_album_is_named():
    [match] = _match(FIRST, (T, "Artist", "Overture", "First OST"))
    assert (match.song_id, match.evidence) == (1, "only_song")


def test_a_title_on_two_albums_is_not_given_to_either_when_another_album_is_named():
    [match] = _match(FIRST + OTHER, (T, "Artist", "Overture", "A Third Album"))
    assert (match.song_id, match.album_id, match.evidence) == (None, None, "other_album")


def test_the_songs_beside_a_play_place_a_title_used_twice_on_one_album():
    opening, _middle, _late, closing = _match(
        FRAMED, (T, "Artist", "Frame", "Framed"), (T + 180, "Artist", "Middle", "Framed"),
        (T + 420, "Artist", "Late", "Framed"), (T + 660, "Artist", "Frame", "Framed"))
    assert (opening.song_id, opening.evidence) == (21, "neighbours")
    assert (closing.song_id, closing.evidence) == (24, "neighbours")


def test_neighbours_place_a_shared_title_sent_without_an_album():
    first, _second = _match(FIRST + OTHER, (T, "Artist", "Overture"), (T + 240, "Artist", "Second Song"))
    assert (first.song_id, first.evidence) == (1, "neighbours")


def test_a_neighbour_from_another_sitting_says_nothing():
    first, _second = _match(FIRST + OTHER, (T, "Artist", "Overture"), (T + 7200, "Artist", "Second Song"))
    assert first.song_id is None


@pytest.mark.parametrize("played, song_id", [(182, 21), (538, 24), (360, None)])
def test_the_played_length_places_a_repeated_title_only_when_it_is_clear(played, song_id):
    match, _next = _match(FRAMED, (T, "Artist", "Frame", "Framed"), (T + played, "Someone", "Else"))
    assert match.song_id == song_id
    assert match.evidence == ("length" if song_id else "ambiguous")
    assert match.album_id == 30, "the play still counts for its album"


def test_a_second_copy_of_an_album_is_the_same_song():
    copy = _album(101, 11, "First (Deluxe Edition)", ["Overture", "Second Song", "Third Song"])
    [match] = _match(FIRST + copy, (T, "Artist", "Overture", "First"))
    assert (match.song_id, match.evidence) == (1, "album")


def test_the_edition_a_play_names_in_full_is_the_one_it_came_from():
    longer = [LocalSong(101, 11, ("Artist",), "Overture", "First (Deluxe Edition)", 1, 1, 300.0)]
    plain, deluxe = _match(FIRST + longer, (T, "Artist", "Overture", "First"),
                           (T + 9000, "Artist", "Overture", "First (Deluxe Edition)"))
    assert (plain.song_id, deluxe.song_id) == (1, 101)


def _two_editions(second_length):
    """One album stored twice; the second edition has an extra track, so its songs are numbered anew."""
    return [LocalSong(1, 10, ("Artist",), "Intro", "Album", 1, 1, 60.0),
            LocalSong(2, 10, ("Artist",), "Song", "Album", 1, 2, 365.0),
            LocalSong(3, 10, ("Artist",), "Intro", "Album", 1, 1, 60.0),
            LocalSong(4, 10, ("Artist",), "Extra", "Album", 1, 2, 10.0),
            LocalSong(5, 10, ("Artist",), "Song", "Album", 1, 3, second_length)]


def test_a_song_numbered_differently_in_a_second_edition_is_the_same_song():
    [match] = _match(_two_editions(366.0), (T, "Artist", "Song", "Album"))
    assert (match.song_id, match.evidence) == (2, "album")


def test_every_copy_of_a_recording_shows_the_same_plays():
    matcher = PlayMatcher(_two_editions(366.0))
    counts = matcher.count_plays(_placed(2, 3) + _placed(5, 1))
    assert counts[2] == counts[5] == SongPlays(4, 0)
    other_recording = PlayMatcher(_two_editions(300.0)).count_plays(_placed(2, 3) + _placed(5, 1))
    assert (other_recording[2], other_recording[5]) == (SongPlays(3, 0), SongPlays(1, 0))


def test_neighbours_place_a_play_by_any_editions_order():
    # Album's second edition alone has Song right after Extra; the play before it was matched to the first edition.
    songs = _two_editions(366.0) + [LocalSong(6, 10, ("Artist",), "Song", "Album", 1, 9, 100.0)]
    matches = _match(songs, (T, "Artist", "Extra", "Album"), (T + 10, "Artist", "Song", "Album"))
    assert (matches[1].song_id, matches[1].evidence) == (2, "neighbours")


def test_totals_by_recording_count_every_play_once():
    songs = _two_editions(366.0)
    matcher = PlayMatcher(songs)
    plays = [Play(T + 9000 * n, "Artist", title, "Album") for n, title in enumerate(["Intro", "Song", "Song", "Extra"])]
    counts = matcher.count_plays(matcher.match_plays(plays))
    assert {song_id: count.total for song_id, count in counts.items()} == {1: 1, 2: 2, 3: 1, 4: 1, 5: 2}
    assert sum({matcher.recording(song_id): count.total for song_id, count in counts.items()}.values()) == len(plays)


def _deluxe(length):
    """The deluxe edition of First as an album of its own, with a new opening track."""
    return [LocalSong(101, 11, ("Artist",), "Prelude", "First (Deluxe Edition)", 1, 1, 90.0),
            LocalSong(102, 11, ("Artist",), "Overture", "First (Deluxe Edition)", 1, 2, length)]


def test_an_edition_that_is_its_own_album_shares_the_plays_of_the_same_recording():
    length = FIRST[0].duration
    counts = PlayMatcher(FIRST + _deluxe(length + 1)).count_plays(_placed(1, 2) + _placed(102, 5))
    assert counts[1] == counts[102] == SongPlays(7, 0)
    counts = PlayMatcher(FIRST + _deluxe(length + 60)).count_plays(_placed(1, 2) + _placed(102, 5))
    assert (counts[1].total, counts[102].total) == (2, 5)


def test_copies_share_an_estimate_and_do_not_weaken_their_albums_part():
    # "Song" is stored twice on Album. Both of its copies are played as often as Road, so the albums halve the title.
    album = _two_editions(366.0) + [LocalSong(6, 10, ("Artist",), "Overture", "Album", 1, 4, 100.0),
                                    LocalSong(7, 10, ("Artist",), "Overture", "Album", 1, 5, 100.0)]
    other = [LocalSong(11, 20, ("Artist",), "Overture", "Other", 1, 1, 200.0),
             *[LocalSong(12 + n, 20, ("Artist",), f"Road {n}", "Other", 1, 2 + n, 200.0) for n in range(3)]]
    placed = [match for song_id in (1, 2, 4, 12, 13, 14) for match in _placed(song_id, 6)]
    counts = PlayMatcher(album + other).count_plays(placed + [Match("ambiguous", None, None, (6, 11))] * 10)
    assert counts[6] == counts[7] == SongPlays(0, 5)
    assert counts[11] == SongPlays(0, 5)


def test_a_title_on_two_discs_is_the_one_on_the_disc_the_sitting_was_of_even_out_of_order():
    songs = [LocalSong(1, 10, ("Artist",), "Song", "Album", 1, 1, 300.0), LocalSong(2, 20, ("Artist",), "Song", "Other", 1, 1, 240.0),
             *[LocalSong(10 + n, 10, ("Artist",), f"Road {n}", "Album", 1, 5 + n, 200.0) for n in range(3)],
             *[LocalSong(20 + n, 20, ("Artist",), f"Shore {n}", "Other", 1, 5 + n, 200.0) for n in range(3)]]
    matches = _match(songs, (T, "Artist", "Shore 2", ""), (T + 300, "Artist", "Song", ""), (T + 600, "Artist", "Shore 0", ""),
                     (T + 90_000, "Artist", "Road 1", ""), (T + 90_300, "Artist", "Road 0", ""), (T + 90_600, "Artist", "Song", ""),
                     (T + 900_000, "Artist", "Song", ""))
    assert [(match.song_id, match.evidence) for match in matches][1] == (2, "neighbours")
    assert matches[5].song_id == 1
    assert matches[6].song_id is None


def test_an_estimate_sits_among_the_plays_of_the_songs_on_its_own_disc():
    # One album, two discs: the first is played daily, the bonus disc twice. Both hold "Song".
    songs = [LocalSong(1, 10, ("Artist",), "Song", "Album", 1, 1, 300.0), LocalSong(2, 10, ("Artist",), "Song", "Album", 2, 1, 240.0),
             *[LocalSong(10 + n, 10, ("Artist",), f"Road {n}", "Album", 1, 2 + n, 200.0) for n in range(3)],
             *[LocalSong(20 + n, 10, ("Artist",), f"Shore {n}", "Album", 2, 2 + n, 200.0) for n in range(3)]]
    placed = [match for n in range(3) for match in _placed(10 + n, 40) + _placed(20 + n, 2)]
    counts = PlayMatcher(songs).count_plays(placed + [Match("ambiguous", None, 10, (1, 2))] * 84)
    assert (counts[1], counts[2]) == (SongPlays(0, 80), SongPlays(0, 4))


def test_another_recording_in_a_second_edition_stays_another_song():
    [match] = _match(_two_editions(300.0), (T, "Artist", "Song", "Album"))
    assert (match.song_id, match.candidates) == (None, (2, 5))


def test_two_equally_long_songs_of_one_album_stored_once_stay_apart():
    songs = [LocalSong(1, 10, ("Artist",), "Silence", "Album", 1, 1, 10.0),
             LocalSong(2, 10, ("Artist",), "Silence", "Album", 1, 2, 10.0)]
    [match] = _match(songs, (T, "Artist", "Silence", "Album"))
    assert (match.song_id, match.candidates) == (None, (1, 2))


def test_an_exact_recording_id_wins_over_the_names():
    songs = [LocalSong(1, 10, ("Artist",), "Overture", "First", 1, 1, 200.0, "AB-1"), *OTHER]
    [match] = PlayMatcher(songs).match_plays([Play(T, "Artist", "Overture", "", "ab-1")])
    assert (match.song_id, match.evidence) == (1, "mbid")


def test_music_not_in_the_library_is_kept_apart():
    [match] = _match(FIRST, (T, "Artist", "Unknown Song", "First"))
    assert (match.song_id, match.evidence) == (None, "not_in_library")


def _sent_as(artist, titles, album="First"):
    return [Play(T + 9000 * n, artist, title, album) for n, title in enumerate(titles)]


def test_an_artist_sent_under_another_name_is_recognised_by_its_songs():
    matcher = PlayMatcher(FIRST + OTHER)
    plays = _sent_as("Künstler", ["Overture", "Second Song", "Third Song", "Not Here"])
    assert [match.evidence for match in matcher.match_plays(plays)] == ["album_title"] * 3 + ["not_in_library"]
    matcher.learn_artist_names(plays)
    assert [match.song_id for match in matcher.match_plays(plays)] == [1, 2, 3, None]
    assert matcher.loved_songs("Künstler", "Second Song") == (2,)


@pytest.mark.parametrize("titles, album", [
    (["Overture", "Second Song"], "First"),
    (["Overture", "Second Song", "Third Song", *(f"Other {n}" for n in range(7))], "First"),
    (["Overture", "Second Song", "Third Song"], "Unknown Album"),
])
def test_a_few_shared_songs_do_not_make_one_artist(titles, album):
    assert PlayMatcher(FIRST).learn_artist_names(_sent_as("Somebody", titles, album)) == {}


def test_a_song_credited_to_the_bands_full_name_is_found_and_own_songs_stay_first():
    band = _album(51, 50, "River", ["Overture", "Bend", "Mouth"], artist="Artist and The Band")
    matcher = PlayMatcher(FIRST + band)
    plays = _sent_as("Artist", ["Overture", "Bend", "Mouth"], "River") + [Play(T + 90000, "Artist", "Overture", "First"),
                                                                      Play(T + 99000, "Artist", "Overture")]
    matcher.learn_artist_names(plays)
    assert [match.song_id for match in matcher.match_plays(plays)] == [51, 52, 53, 1, 1]


def _learned(songs, plays):
    matcher = PlayMatcher(songs)
    matcher.learn_names(plays)
    return [(match.evidence, match.song_id) for match in matcher.match_plays(plays)]


@pytest.mark.parametrize("held, sent", [("Winter Mon Amur", "Winter Mon Amour"),
                                        ("The Return: Joseph Part II", "The Return - Joseph, Pt. Two")])
def test_an_album_spelled_differently_is_the_same_album(held, sent):
    songs = _album(1, 10, held, ["Overture", "Second Song"]) + OTHER
    assert _learned(songs, _sent_as("Artist", ["Overture", "Second Song"], sent)) == [("album", 1), ("album", 2)]


@pytest.mark.parametrize("title, album", [("Right Song", "Right Album"), ("Wrng Sg", "Quite Another Name")])
def test_a_corrected_song_is_found_by_its_corrected_names_and_by_the_files(title, album):
    song = LocalSong(1, 10, ("Artist",), "Right Song", "Right Album", 1, 1, 200.0,
                     tag_title="Wrng Sg", tag_album="Quite Another Name")
    [match] = _match([song], (T, "Artist", title, album))
    assert (match.evidence, match.song_id) == ("album", 1)


def test_another_part_is_another_album_but_the_artists_only_song_of_a_title_is_found_there():
    songs = _album(1, 10, "The Return Part 1", ["Overture", "Second Song"])
    assert _learned(songs, _sent_as("Artist", ["Overture", "New", "Newer"], "The Return Part 2"))[0] == (
        "only_song", 1)


@pytest.mark.parametrize("sent, held, song_id", [
    ("Secnd Song", "Second Song", 2), ("Road Part 2", "Road Part 1", None), ("Something Else", "Second Song", None)])
def test_a_title_with_a_typo_is_found_among_the_artists_songs(sent, held, song_id):
    songs = _album(1, 10, "First", ["Overture", held])
    [(_evidence, found)] = _learned(songs, _sent_as("Artist", [sent]))
    assert found == song_id


def test_a_typo_that_fits_two_titles_fits_none():
    songs = _album(1, 10, "First", ["National Anthem Iran", "National Anthem Iraq"])
    assert _learned(songs, _sent_as("Artist", ["National Anthem Irat"])) == [("not_in_library", None)]


def test_library_songs_played_from_a_compilation_or_single_the_library_lacks_are_matched():
    assert _learned(FIRST, _sent_as("Artist", ["Second Song", "Third Song"], "The Best Of")) == [
        ("repeated_song", 2), ("repeated_song", 3)]
    assert _learned(FIRST, _sent_as("Artist", ["Second Song"], "Second Song - Single")) == [("repeated_song", 2)]


# An album the library lacks that repeats its songs: the artist's only song of the title, whatever length was heard.
@pytest.mark.parametrize("heard, song_id", [(200, 2), (205, 2), (260, 2)])
def test_a_song_played_from_an_album_the_library_lacks_is_the_artists_only_song_of_that_title(heard, song_id):
    songs = _album(1, 10, "First", ["Overture", "Second Song", "Third Song"], durations={1: 200.0, 2: 200.0, 3: 200.0})
    plays = [Play(T, "Artist", "Second Song", "Untold"), Play(T + heard, "Artist", "Third Song", "Untold")]
    assert _learned(songs, plays)[0][1] == song_id


def test_a_live_album_or_an_album_with_one_shared_title_is_not_a_repeat():
    # Its songs are other takes, which the library lacks: they count on the studio ones until it has them.
    assert _learned(FIRST, _sent_as("Artist", ["Second Song", "Third Song"], "Live in Town")) == [
        ("other_version", 2), ("other_version", 3)]
    assert _learned(FIRST + OTHER, _sent_as("Artist", ["Overture", "Unknown", "Unheard"], "Missing Album"))[0] == (
        "other_album", None)


def test_a_love_marks_every_song_of_that_title():
    matcher = PlayMatcher(FIRST + OTHER)
    assert matcher.loved_songs("Artist", "Overture") == (1, 11)
    assert matcher.loved_songs("Artist", "River") == (13,)
    assert matcher.loved_songs("Artist", "Unheard") == ()


def _in_a_row(artist, album, titles, lengths):
    plays, at = [], T
    for title, length in zip(titles, lengths):
        plays.append(Play(at, artist, title, album))
        at += length
    return plays


LENGTHS = {1: 190.0, 2: 128.0, 3: 134.0, 4: 184.0, 5: 81.0, 6: 240.0}
JAPANESE = _album(41, 50, "青と白", ["あおい朝", "みち", "しずかな部屋", "よる", "かぜの子", "かえり道"], durations=LENGTHS)
TRANSLATED = ["One Day", "Road", "Empty Hall", "Night", "Dragon Boy", "Homeward"]


def test_translated_titles_are_matched_by_their_order_and_lengths():
    known = [Play(T - 9000, "Artist", "Second Song", "First"), Play(T - 8760, "Artist", "Unknown", "First")]
    plays = _in_a_row("Artist", "Spirited", TRANSLATED, [190, 128, 135, 183, 81, 240])
    later = Play(T + 90_000, "Artist", "Night", "Spirited")
    learned = _learned(FIRST + JAPANESE, [*known, *plays, later])[2:]
    assert learned == [("album_order", song) for song in (41, 42, 43, 44, 45, 46, 44)]


def test_titles_in_the_songs_own_alphabet_that_share_no_word_are_not_matched_by_order():
    known = [Play(T - 9000, "Artist", "Second Song", "First"), Play(T - 8760, "Artist", "Unknown", "First")]
    latin = _album(41, 50, "Blue", ["Morning", "Path", "Quiet Room", "Dusk", "Wind Child", "Way Back"], durations=LENGTHS)
    sent = ["One Day", "Road", "Quiet Hall", "Night", "Dragon Boy", "Homeward"]
    learned = _learned(FIRST + latin, [*known, *_in_a_row("Artist", "Spirited", sent, [190, 128, 135, 183, 81, 240])])[2:]
    assert [song for _why, song in learned] == [None, None, 43, None, None, None]


def test_plays_stamped_when_a_song_ended_are_not_placed_one_song_off():
    # Three known songs show how this player stamps: each wait is the length of the song after it.
    known = _album(61, 60, "Known", ["Alpha", "Beta", "Gamma", "Delta"], durations={1: 100.0, 2: 150.0, 3: 210.0, 4: 330.0})
    lengths = [100, 150, 210, 330, 190, 128, 134, 184, 81, 240]
    titles = [("Known", title) for title in ("Alpha", "Beta", "Gamma", "Delta")] + [("Spirited", title) for title in TRANSLATED]
    plays, at = [], T
    for (album, title), length in zip(titles, lengths):
        at += length
        plays.append(Play(at, "Artist", title, album))
    assert [song for _why, song in _learned(known + JAPANESE, plays)][5:] == [42, 43, 44, 45, 46]


def test_without_any_sign_of_how_plays_are_stamped_the_order_says_nothing():
    plays = _in_a_row("Artist", "Spirited", TRANSLATED, [190, 128, 135, 183, 81, 240])
    assert {song for _why, song in _learned(JAPANESE, plays)} == {None}


@pytest.mark.parametrize("artist, lengths", [
    ("Artist", [190, 128, 300, 90, 81, 240]), ("Someone Else", [190, 128, 135, 183, 81, 240]),
    ("Artist", [240] * 6)])
def test_other_lengths_or_another_artist_match_nothing(artist, lengths):
    known = [Play(T - 9000, "Artist", "Second Song", "First"), Play(T - 8760, "Artist", "Unknown", "First")]
    plays = _in_a_row(artist, "Spirited", TRANSLATED, lengths)
    assert {song for _why, song in _learned(FIRST + JAPANESE, [*known, *plays])[2:]} == {None}


@pytest.mark.parametrize("sent, song_id", [
    ("02. Second Song", 2), ("Artist - Second Song", 2), ("02.Artist - Second Song", 2), ("II. Second Song", 2),
    ("Third Song (サード)", 3), ("99 Second Song", None)])
def test_a_number_the_artist_or_another_script_in_the_title_is_set_aside(sent, song_id):
    [match] = _match(FIRST, (T, "Artist", sent, "First"))
    assert match.song_id == song_id


@pytest.mark.parametrize("held, sent, same", [
    ("Suite, Part 3: Low", "Low", True), ("Choice (We Stand)", "Choice", True), ("Choice (live)", "Choice", False),
    ("Creation", "Creation: One Mind/In Light", True), ("Creation", "Creation: One Mind", True)])
def test_a_title_may_leave_out_its_suite_its_note_or_name_its_parts(held, sent, same):
    [match] = _match(_album(1, 10, "First", [held, "Other"]), (T, "Artist", sent, "First"))
    assert match.song_id == 1 and (match.evidence != "other_version") is same


def test_the_closest_spelling_wins_over_a_title_without_its_note():
    songs = _album(1, 10, "First", ["Along the Road", "Along the Road (new version)"])
    [match] = _match(songs, (T, "Artist", "Along the Road (newer version)", "First"))
    assert match.song_id == 2


@pytest.mark.parametrize("held, sent, same", [
    ("Passion: Music for a Film", "Passion", True), ("Passion Live in Town", "Passion", False),
    ("Passion II", "Passion", False), ("Passion", "Passion at the Hall", False), ("Passion Part Two", "Passion", False)])
def test_an_album_sent_by_the_beginning_of_its_name_is_that_album(held, sent, same):
    learned = _learned(_album(1, 10, held, ["One", "Two"]), _sent_as("Artist", ["One"], sent))
    assert (learned == [("album", 1)]) is same


def test_a_title_cut_off_by_an_old_tag_is_its_only_continuation():
    songs = _album(1, 10, "First", ["Suite of the Long Road (Theme From Afar)", "Suite", "Short"])
    [cut, short] = _match(songs, (T, "Artist", "Suite of the Long Road (Theme ", "First"), (T + 9000, "Artist", "Sho", "First"))
    assert (cut.song_id, short.song_id) == (1, None)


def test_garbled_names_match_the_song_they_were_written_for():
    songs = _album(1, 10, "時速", ["青葉抄", "夢"], artist="Bjørn")
    damaged = [name.encode("cp932").decode("cp1251") for name in ("夢", "時速")]
    [match] = _match(songs, (T, "Bjшrn", *damaged))
    assert (match.song_id, match.evidence) == (2, "album")


def test_a_kana_title_matches_its_latin_spelling():
    songs = _album(1, 10, "First", ["さくら", "桜"])
    assert _match(songs, (T, "Artist", "Sakura", "First"))[0].song_id == 1


def test_an_edition_shares_its_counts_though_a_few_lengths_differ():
    durations = {1: 304.0, 2: 200.0, 3: 180.0, 4: 260.0}
    titles = ["One", "Two", "Three", "Four"]
    first = _album(1, 10, "Same", titles, durations=durations)
    second = _album(11, 20, "Same", titles, durations={1: 330.0, 2: 204.0, 3: 176.0, 4: 264.0})
    matches = _match(first + second, (T, "Artist", "One", "Same"))
    counts = PlayMatcher(first + second).count_plays(matches)
    assert (counts[1], counts[11]) == (SongPlays(1, 0), SongPlays(1, 0))


def test_a_new_recording_of_a_whole_album_keeps_its_own_counts():
    titles = ["One", "Two", "Three", "Four"]
    first = _album(1, 10, "Same", titles, durations={1: 304.0, 2: 200.0, 3: 180.0, 4: 260.0})
    again = _album(11, 20, "Same", titles, durations={1: 330.0, 2: 214.0, 3: 181.0, 4: 280.0})
    assert PlayMatcher(first + again).recording(11) == 11


@pytest.mark.parametrize("held, sent", [("'74", "'74"), ("I Hold the Lantern High", "I Hold the Lantern High"),
                                        ("Tie Your Lantern Down", "Tie You Lantern Down")])
def test_a_live_albums_song_counts_on_the_studio_one_whatever_its_name_is_made_of(held, sent):
    [match] = _match([LocalSong(1, 10, ("Artist",), held, "First", None, 2, 340.0)], (T, "Artist", sent, "Live at the Pier CD1"))
    assert (match.song_id, match.evidence) == (1, "other_version")


def test_a_title_an_old_tag_cut_off_is_the_played_one_on_the_album_the_play_names():
    songs = [LocalSong(1, 10, ("Artist",), "Instrumental (Lantern Tide / D", "Pier Nights - Live", None, 5, 209.0),
             LocalSong(2, 11, ("Artist",), "Lantern Tide (Deep Harbour)", "Elsewhere", None, 6, 209.0),
             LocalSong(3, 10, ("Artist",), "Other Song", "Pier Nights - Live", None, 6, 300.0)]
    [match] = _match(songs, (T, "Artist", "Instrumental (Lantern Tide / Deep Harbour)", "Pier Nights - Live"))
    assert match.song_id == 1


def test_a_short_name_with_another_word_is_another_song():
    [match] = _match([LocalSong(1, 10, ("Artist",), "Flight", "First", None, 2, 340.0)], (T, "Artist", "Fight", "Live at the Pier"))
    assert match.song_id is None


def test_an_album_named_with_an_ordinal_is_the_one_named_with_its_number():
    songs = [LocalSong(1, 10, ("Artist",), "Song", "Keeper of the Seven Lamps, Pt. 2", None, 2, 280.0),
             LocalSong(2, 11, ("Artist",), "Song", "Elsewhere", None, 2, 262.0)]
    [match] = _match(songs, (T, "Artist", "Song", "Keeper of Seventh Lamps, Pt 2"))
    assert match.song_id == 1


@pytest.mark.parametrize("sent, album", [("Song - Live - 1991", "Elsewhere"), ("Song - 2012 - Remaster", "Elsewhere"),
                                         ("Song - Mono", "Elsewhere"), ("Song (Somebody cover)", "Elsewhere"),
                                         ("Song (Radio Edit)", "Song")])
def test_a_version_the_library_lacks_counts_on_the_one_it_has_however_its_note_is_written(sent, album):
    [match] = _match([LocalSong(1, 10, ("Artist",), "Song", "First", None, 2, 340.0)], (T, "Artist", sent, album))
    assert (match.song_id, match.evidence) == (1, "other_version")


def test_a_play_is_of_the_albums_own_disc_and_not_of_a_labelled_bonus_disc_with_the_same_titles():
    songs = [LocalSong(1, 10, ("Artist",), "Song", "First", None, 2, 340.0, folder="First"),
             LocalSong(2, 10, ("Artist",), "Song", "First", None, 2, 390.0, folder="CD2 (instrumental)")]
    plain, labelled = _match(songs, (T, "Artist", "Song", "First"), (T + 9000, "Artist", "Song", "First (Instrumental)"))
    assert (plain.song_id, plain.evidence) == (1, "full_title")
    assert (labelled.song_id, labelled.evidence) == (2, "other_version")
    # Another album's folder says nothing about which of two albums was played.
    remix = [songs[0], replace(songs[1], album_id=20, folder="First (Remix)")]
    assert _match(remix, (T, "Artist", "Song", "First"))[0].evidence == "ambiguous"


def test_a_disc_folder_called_bonus_or_extra_holds_other_recordings_of_the_albums_songs():
    songs = [LocalSong(1, 10, ("Artist",), "Song", "First", 1, 2, 346.0, folder="CD1"),
             LocalSong(2, 10, ("Artist",), "Song", "First", 2, 3, 340.0, folder="CD2 (Bonus)")]
    assert _match(songs, (T, "Artist", "Song", "First"))[0].song_id == 1
    assert _match(songs, (T, "Artist", "Song", "First Extra Disc Limited Edition"))[0].song_id != 1
    # "+ bonus tracks" is said of the whole album, so it does not make the other disc the album's own.
    whole = [replace(songs[0], folder="First + Bonus Tracks"), replace(songs[1], folder="CD2")]
    assert _match(whole, (T, "Artist", "Song", "First"))[0].evidence == "ambiguous"


def test_a_file_without_an_album_is_a_copy_of_the_song_as_long_as_it():
    own, bonus = (LocalSong(1, 10, ("Artist",), "Song", "First", 1, 2, 346.0),
                  LocalSong(2, 10, ("Artist",), "Song", "First", 2, 3, 340.0, folder="CD2 (Bonus)"))
    loose = LocalSong(3, None, ("Artist",), "Song", "", None, 41, 346.0)
    matcher = PlayMatcher([own, bonus, loose])
    assert [matcher.recording(song_id) for song_id in (1, 2, 3)] == [1, 2, 1]
    # The copy shows the song's plays; they are counted once.
    counts = matcher.count_plays(matcher.match_plays([Play(T, "Artist", "Song", "First")]))
    assert (counts[1].exact, counts[3].exact) == (1, 1) and 2 not in counts
    # Another length is another recording, and an unknown one says nothing.
    for length in (300.0, None):
        assert PlayMatcher([own, bonus, replace(loose, duration=length)]).recording(3) == 3


def test_a_file_without_an_album_never_makes_two_recordings_one():
    songs = [LocalSong(5, 10, ("Artist",), "Song", "First", 1, 2, 346.0),
             LocalSong(6, 20, ("Artist",), "Song", "Second", 1, 2, 349.0)]
    loose = LocalSong(1, None, ("Artist",), "Song", "", None, None, 347.5)
    assert [PlayMatcher([*songs, loose]).recording(song_id) for song_id in (1, 5, 6)] == [1, 5, 6]
    # The album its own tags name decides.
    tagged = PlayMatcher([*songs, replace(loose, tag_album="Second")])
    assert [tagged.recording(song_id) for song_id in (1, 5, 6)] == [1, 5, 1]


@pytest.mark.parametrize("sent, held, placed", [
    ("Go Home Mr. Dull Man", "Go Home Mister Dull Man", True), ("Harbour of Nine Lamps", "Harbour of the Nine Lamps", True),
    ("Fight", "Flight", False), ("Main Title", "Main Titles", False)])
def test_an_only_song_written_a_little_differently_is_the_one_from_any_album(sent, held, placed):
    matcher = PlayMatcher([LocalSong(1, 10, ("Artist",), held, "First", 1, 2, 240.0)])
    [match] = matcher.match_plays([Play(T, "Artist", sent, "Collected")])
    assert (match.song_id == 1) is placed


@pytest.mark.parametrize("sent, held", [
    ("Winter Fair - CD II", "Winter Fair"), ("Winter Fair", "Winter Fair[2004, Example Records XX 0000 CD]"),
    ("Winter Fair", "Winter Fair [Example Music 0000000]")])
def test_a_disc_or_pressing_note_is_no_part_of_the_album_name(sent, held):
    matcher = PlayMatcher([LocalSong(1, 10, ("Artist",), "Song", "Other", 1, 2, 366.0),
                           LocalSong(2, 20, ("Artist",), "Song", held, 2, 2, 350.0)])
    [match] = matcher.match_plays([Play(T, "Artist", "Song", sent)])
    assert (match.song_id, match.evidence) == (2, "album")


def test_the_albums_own_song_comes_before_a_file_tagged_with_the_album():
    matcher = PlayMatcher([LocalSong(1, None, ("Artist",), "Song", "", None, 6, 228.0, tag_album="First"),
                           LocalSong(2, 10, ("Artist",), "Song", "First", 1, 3, 225.0)])
    assert matcher.recording(1) == 1
    [match] = matcher.match_plays([Play(T, "Artist", "Song", "First")])
    assert (match.song_id, match.evidence) == (2, "album")


def test_a_version_the_library_lacks_counts_on_the_one_it_has_until_it_is_there():
    held = [LocalSong(1, 10, ("Artist",), "Long Song", "First", 1, 2, 354.0, year=1975),
            LocalSong(2, 20, ("Artist",), "Long Song", "Collected", 1, 2, 300.0, year=1981),
            LocalSong(3, 10, ("Artist",), "Overture", "First", 1, 1, 60.0, year=1975)]
    plays = [Play(T, "Artist", "Long Song", "Live in Town"), Play(T + 9000, "Artist", "Long Song (Radio Edit)", "Long Song"),
             Play(T + 18000, "Artist", "Another Song", "Live in Town"), Play(T + 27000, "Artist", "Overture", "Live in Town")]
    matches = PlayMatcher(held).match_plays(plays)
    assert [(match.song_id, match.evidence) for match in matches[:2]] == [(1, "other_version")] * 2
    # Another song is never offered, nor is a name that many pieces share.
    assert [match.song_id for match in matches[2:]] == [None, None]
    # With the album there, its plays leave the studio song for it.
    live = LocalSong(4, 30, ("Artist",), "Long Song", "Live in Town", 1, 5, 330.0, year=1979)
    matches = PlayMatcher([*held, live]).match_plays(plays)
    assert [match.song_id for match in matches[:2]] == [4, 1]


def test_the_named_albums_song_comes_before_a_nearer_title_on_another_album():
    matcher = PlayMatcher([
        LocalSong(1, 10, ("Artist",), "Lighthouse, Pt. 1: The Keeper and the Ladder", "Lamps and Ladders", 1, 5, 570.0),
        LocalSong(2, 20, ("Artist",), "Lighthouse Pt. 1", "Live Evenings", 1, 2, 636.0)])
    [match] = matcher.match_plays([Play(T, "Artist", "Lighthouse Part 1", "Lamps and Ladders")])
    assert (match.song_id, match.evidence) == (1, "album_title")


def test_two_files_without_an_album_are_copies_of_each_other():
    first = LocalSong(1, None, ("Artist",), "Song", "", None, None, 200.0)
    assert PlayMatcher([first, replace(first, id=2, duration=201.0)]).recording(2) == 1


def test_a_title_sent_without_a_label_is_the_song_without_one():
    songs = [LocalSong(1, 10, ("Artist",), "Song", "First", 1, 2, 340.0),
             LocalSong(2, 10, ("Artist",), "Song (alternate mix)", "First", 1, 3, 346.0, tag_title="Song")]
    [match] = _match(songs, (T, "Artist", "Song", "First"))
    assert (match.song_id, match.evidence) == (1, "full_title")


def test_another_albums_label_does_not_decide_between_albums():
    songs = [LocalSong(1, 10, ("Artist",), "Act I: Song", "Studio", 1, 2, 60.0, tag_title="Song"),
             LocalSong(2, 20, ("Artist",), "Song", "Live in Town", 1, 3, 100.0)]
    assert _match(songs, (T, "Artist", "Song"))[0].evidence == "ambiguous"


def test_an_unknown_artist_sharing_a_name_and_songs_is_the_library_artist():
    songs = [LocalSong(index, None, ("Collective of Nalich",), title) for index, title in enumerate(["Sea", "Sky", "Sun"], 1)]
    plays = [Play(T + index * 9000, "Petr Nalich", title) for index, title in enumerate(["Sea", "Sky", "Sun"])]
    assert [song for _why, song in _learned(songs, plays)] == [1, 2, 3]
    other = [Play(play.timestamp, "Cover Band", play.title) for play in plays]
    assert {song for _why, song in _learned(songs, other)} == {None}


@pytest.mark.parametrize("left, right", [
    ("Song - 2011 Remaster", "Song"), ("Song (Remastered 2009)", "Song"), ("Song [Explicit]", "Song"),
    ("Song (feat. Guest)", "Song"), ("Rock & Roll", "Rock and Roll"), ("Don’t Stop", "Don't Stop"),
    ("Осень", "Osen"), ("Été", "Ete"),
])
def test_spellings_of_one_recording_share_a_title(left, right):
    assert title_key(left) == title_key(right)


@pytest.mark.parametrize("left, right", [
    ("Song (Live)", "Song"), ("Song (Demo)", "Song"), ("Song - Acoustic", "Song"), ("Part 1", "Part 2"),
    ("春", "夏"), ("?", "!"), ("Remastered", "Explicit"),
])
def test_other_recordings_and_titles_stay_apart(left, right):
    assert title_key(left) != title_key(right)


@pytest.mark.parametrize("left, right, same", [
    ("Album (Deluxe Edition)", "Album", True), ("Album [Disc 2]", "Album", True), ("Album CD1", "Album", True),
    ("Album (Remastered) [Bonus Tracks Version]", "Album", True), ("Album Vol. 1", "Album Vol. 2", False),
    ("Album (Live)", "Album", False),
    ("Album (20th Anniversary Edition Remix)", "Album", False), ("Album (Orchestral Version)", "Album", False), ("?", "??", False),
])
def test_editions_of_one_album_share_a_key(left, right, same):
    assert (album_key(left) == album_key(right)) is same


def test_a_leading_article_does_not_make_another_artist():
    assert artist_key("The Lanterns") == artist_key("lanterns")
    assert artist_key("The The") == "the"


def test_an_instrumental_version_whose_corrected_title_lost_the_word_keeps_its_own_plays():
    # A second disc repeats the album without vocals; the correction named both songs alike.
    songs = [LocalSong(1, 10, ("Artist",), "Harbour", "First", 1, 1, 240.0),
             LocalSong(2, 10, ("Artist",), "Harbour", "First", 2, 1, 240.0, tag_title="Harbour (instrumental version)")]

    sung, alone, instrumental = _match(
        songs, (T, "Artist", "Harbour", "First"), (T + 9000, "Artist", "Harbour"),
        (T + 18000, "Artist", "Harbour (Instrumental Version)", "First"))

    assert [sung.song_id, alone.song_id, instrumental.song_id] == [1, 1, 2]


def test_a_song_as_long_on_a_compilation_is_the_same_recording_and_a_longer_live_take_is_not():
    songs = (_album(1, 10, "First", ["Harbour", "Second Song"], durations={1: 264.0})
             + _album(11, 20, "Best Of", ["Road", "Harbour"], durations={2: 265.0})
             + _album(21, 30, "On Stage", ["Harbour"], durations={1: 303.0}))
    matcher = PlayMatcher(songs)

    assert matcher.recording(12) == matcher.recording(1) != matcher.recording(21)


def test_plays_naming_a_years_remix_go_to_that_years_copy_which_keeps_its_own_plays():
    first = [LocalSong(1 + index, 10, ("Artist",), title, "First", 1, index + 1, 240.0 + index, year=2004)
             for index, title in enumerate(["Harbour", "Road", "River"])]
    remix = [LocalSong(11 + index, 20, ("Artist",), title, "First", 1, index + 1, 241.0 + index, year=2025)
             for index, title in enumerate(["Harbour", "Road", "River"])]
    plays = [Play(T, "Artist", "Harbour - 2025 Remixed & Remastered", "First (2025 Remixed & Remastered)"),
             Play(T + 9000, "Artist", "Harbour", "First")]
    matcher = PlayMatcher(first + remix)
    matcher.learn_names(plays)

    remixed, _other = matcher.match_plays(plays)
    counts = matcher.count_plays([remixed])

    assert remixed.song_id == 11
    assert counts[11].total == 1 and 1 not in counts


def test_a_play_older_than_a_later_copy_of_the_album_belongs_to_the_earlier_copy():
    first = [LocalSong(1, 10, ("Artist",), "Harbour", "First", 1, 1, 240.0, year=2004)]
    later = [LocalSong(11, 20, ("Artist",), "Harbour", "First", 1, 1, 300.0, year=2025)]
    in_2010, in_2026 = _match(first + later, (1_275_000_000, "Artist", "Harbour", "First"),
                              (1_790_000_000, "Artist", "Harbour", "First"))

    assert (in_2010.song_id, in_2026.song_id, in_2026.evidence) == (1, None, "ambiguous")


@pytest.mark.parametrize("sent, album, song_id", [
    ("Overture, Whirl", "Storm", 1), ("Overture, Whirl", "Elsewhere", None), ("Second Sung Again", "Storm", None),
    ("Second Song (Instrumental)", "Storm", 2)])
def test_a_loosely_alike_title_is_the_song_only_on_the_album_the_play_names(sent, album, song_id):
    songs = _album(1, 10, "Storm", ["The Storm: I. Overture / Whirl", "Second Song"])
    [(_evidence, found)] = _learned(songs, _sent_as("Artist", [sent], album))
    assert found == song_id


def test_a_song_credited_to_someone_else_is_found_by_its_album_and_title():
    songs = _album(1, 10, "The Film Soundtrack", ["Main Title", "The Chase"], artist="Various Artists")
    main, other_album, unknown = _match(songs, (T, "A Singer", "Main Title", "The Film Soundtrack"),
                                        (T + 900, "A Singer", "Main Title", "Another Film"),
                                        (T + 1800, "A Singer", "Unheard", "The Film Soundtrack"))
    assert (main.song_id, main.evidence, other_album.song_id, unknown.song_id) == (1, "album_title", None, None)


def test_of_two_albums_of_one_name_the_song_crediting_the_plays_artist_is_found():
    film = _album(1, 10, "The Film", ["Main Title"], artist="A Singer & Friends")
    cover = _album(11, 20, "The Film", ["Main Title"], artist="Town Orchestra", durations={1: 300.0})
    by_singer, by_nobody = _match(film + cover, (T, "A Singer", "Main Title", "The Film"),
                                  (T + 900, "Somebody Else", "Main Title", "The Film"))
    assert (by_singer.song_id, by_nobody.song_id) == (1, None)


def test_musicbrainz_recordings_decide_whether_a_song_on_another_album_is_the_same():
    def song(song_id, album_id, album, length, recording):
        return LocalSong(song_id, album_id, ("Artist",), "Harbour", album, 1, 1, length, recording)
    matcher = PlayMatcher([song(1, 10, "First", 240.0, "aa"), song(2, 20, "Collected", 251.0, "AA"),
                           song(3, 30, "Later", 240.0, "bb"), song(4, 40, "Unknown", 240.0, "")])
    # The same recording whatever the lengths; another one though as long; unknown falls back to the lengths.
    assert [matcher.recording(song_id) for song_id in (1, 2, 3, 4)] == [1, 1, 3, 1]


def _sound(seed: int) -> bytes:
    return random.Random(seed).randbytes(1600)


@pytest.mark.parametrize("first, second, same", [
    # The sound decides over place and length: another take as long, or one recording in two places.
    ((10, "First", 1, 240.0, "", 1), (20, "Collected", 5, 240.0, "", 2), False),
    ((10, "First", 1, 240.0, "", 1), (20, "First", 1, 240.0, "", 2), False),
    ((10, "First", 1, 240.0, "", 1), (20, "Collected", 5, 250.0, "", 1), True),
    ((None, "", None, 240.0, "", 1), (20, "Collected", 5, 240.0, "", 1), True),
    # An edit begins like the whole song; its length still tells them apart.
    ((10, "First", 1, 240.0, "", 1), (20, "Collected", 5, 420.0, "", 1), False),
    # MusicBrainz's word comes first.
    ((10, "First", 1, 240.0, "aa", 1), (20, "Collected", 5, 240.0, "bb", 1), False),
    ((10, "First", 1, 240.0, "aa", 1), (20, "Collected", 5, 240.0, "aa", 2), True),
    # A sound not worked out yet leaves it to the lengths.
    ((10, "First", 1, 240.0, "", 1), (20, "Collected", 5, 241.0, "", None), True),
    ((10, "First", 1, 240.0, "", None), (20, "Collected", 5, 250.0, "", None), False),
])
def test_what_two_songs_sound_like_decides_after_musicbrainz_and_before_their_lengths(first, second, same):
    songs = [LocalSong(song_id, album_id, ("Artist",), "Harbour", album, 1, number, length, recording,
                       fingerprint=b"" if seed is None else _sound(seed))
             for song_id, (album_id, album, number, length, recording, seed) in enumerate((first, second), 1)]
    assert (PlayMatcher(songs).recording(2) == 1) is same


@pytest.mark.parametrize("album, same", [("Collected", True), ("First (Instrumental)", False)])
def test_songs_that_sound_nearly_alike_are_one_when_as_long_unless_an_album_calls_itself_another_version(album, same):
    first = _sound(1)
    nearly = bytes(value ^ 0x10 for value in first)
    songs = [LocalSong(1, 10, ("Artist",), "Harbour", "First", 1, 1, 240.0, fingerprint=first),
             LocalSong(2, 20, ("Artist",), "Harbour", album, 1, 5, 240.0, fingerprint=nearly)]
    assert same_recording(first, nearly) is None
    assert (PlayMatcher(songs).recording(2) == 1) is same


def test_an_editions_longer_song_that_sounds_different_is_another_recording():
    def edition(first_id, album_id, sound, length):
        return [LocalSong(first_id + place, album_id, ("Artist",), title, "First", 1, place + 1, seconds, fingerprint=heard)
                for place, (title, seconds, heard) in enumerate((
                    ("Overture", 200.0, b""), ("Second Song", 210.0, b""), ("Harbour", length, _sound(sound))))]
    for sound, same in ((1, True), (2, False)):
        matcher = PlayMatcher([*edition(1, 10, 1, 240.0), *edition(11, 20, sound, 300.0)])
        assert (matcher.recording(13) == 3) is same


def test_only_songs_sharing_a_title_need_their_sound_and_only_where_musicbrainz_does_not_know_them():
    def song(song_id, title, recording="", artist="Artist"):
        return LocalSong(song_id, song_id * 10, (artist,), title, f"Album {song_id}", 1, 1, 240.0, recording)
    matcher = PlayMatcher([song(1, "Harbour"), song(2, "Harbour", "aa"), song(3, "Alone"),
                           song(4, "Known", "bb"), song(5, "Known", "cc"), song(6, "Alone", artist="Another")])
    assert matcher.songs_to_compare() == [1, 2]


@pytest.mark.parametrize("lengths, song_id", [((200, 201, 199), 2), ((90, 95, 300), None), ((200,), None)])
def test_a_title_holding_the_artists_one_such_title_is_that_song_when_the_plays_last_as_long(lengths, song_id):
    songs = _album(1, 10, "First", ["Overture", "Second Song", "Third Song"], durations={2: 200.0})
    plays, at = [], T
    for length in lengths:
        plays += [Play(at, "Artist", "This Is My Second Song", "Collected"), Play(at + length, "Artist", "Overture", "First")]
        at += 9000
    assert _learned(songs, plays)[0][1] == song_id


def test_a_love_under_another_credit_marks_the_song_its_plays_are_of():
    """A love names no album; the plays of its artist and title did."""
    matcher = PlayMatcher(FIRST + OTHER)
    plays = [Play(T, "A Singer", "Second Song", "First"), *_sent_as("A Singer", ["Third Song"])]
    matcher.learn_names(plays)
    assert [match.song_id for match in matcher.match_plays(plays)] == [2, 3]
    assert matcher.loved_songs("A Singer", "Second Song") == (2,)


@pytest.mark.parametrize("sent, album, songs", [
    ("Second Song / Third Song", "First", (2, 3)), ("Second Song/Third Song", "First", (2, 3)),
    ("Second Song / Third Song", "", (2, 3)),
    # Not neighbours, not on the album named, or one part the library lacks: no combined play.
    ("Overture / Third Song", "First", None), ("Second Song / Third Song", "Other", None),
    ("Second Song / Fourth Song", "First", None)])
def test_two_songs_sent_as_one_title_count_the_play_on_each_when_they_follow_each_other(sent, album, songs):
    matcher = PlayMatcher(FIRST + OTHER)
    [match] = matcher.match_plays([Play(T, "Artist", sent, album)])
    if songs is None:
        assert match.evidence != "combined"
        return
    assert (match.evidence, match.song_id, match.candidates) == ("combined", songs[0], songs)
    assert matcher.count_plays([match]) == {song_id: SongPlays(1, 0) for song_id in songs}
