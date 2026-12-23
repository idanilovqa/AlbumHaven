"""One Last.fm play or love belongs to one local song, or to none."""
from __future__ import annotations

import pytest

from music_app.services.lastfm_play_matching import LocalSong, Match, Play, PlayMatcher, SongPlays, album_key, artist_key, title_key

T = 1_700_000_000


def _album(first_id, album_id, album, titles, *, artist="Artist", durations=None):
    return [LocalSong(first_id + index, album_id, (artist,), title, album, 1, index + 1,
                      (durations or {}).get(index + 1, 240.0)) for index, title in enumerate(titles)]


FIRST = _album(1, 10, "First", ["Overture", "Second Song", "Third Song"])
OTHER = _album(11, 20, "Other", ["Overture", "Road", "River"])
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


def test_albums_never_played_otherwise_share_by_their_popularity():
    matcher = PlayMatcher(FIRST + OTHER)
    undecided = [Match("ambiguous", None, None, (1, 11))] * 8
    popular = {10: 3000.0, 20: 1000.0}
    counts = matcher.count_plays(undecided, popular)
    assert (counts[1].estimated, counts[11].estimated) == (6, 2)
    own = matcher.count_plays(undecided + _placed(12, 4), popular)
    assert (own[11].estimated, 1 in own and own[1].estimated or 0) == (8, 0), "the listener's own plays come first"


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
    third = _album(41, 40, "Third", ["Overture", "Last"])
    counts = PlayMatcher(FIRST + OTHER + third).count_plays(
        _placed(2, 3) + _placed(12, 2) + _placed(42, 1) + [Match("ambiguous", None, None, (1, 11, 41))] * plays)
    assert sum(song.estimated for song in counts.values()) == plays


def test_plays_from_an_album_not_in_the_library_are_not_divided():
    assert PlayMatcher(FIRST).count_plays([Match("other_album", None, None, (1,)), Match("not_in_library")]) == {}


def test_a_play_from_an_album_not_in_the_library_is_not_given_to_another_albums_song():
    [match] = _match(FIRST, (T, "Artist", "Overture", "A Third Album"))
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
    assert [match.evidence for match in matcher.match_plays(plays)] == ["not_in_library"] * 4
    matcher.learn_artist_names(plays)
    assert [match.song_id for match in matcher.match_plays(plays)] == [1, 2, 3, None]
    assert matcher.match_love("Künstler", "Second Song", T, plays, matcher.match_plays(plays)).song_id == 2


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


def test_another_part_is_another_album():
    songs = _album(1, 10, "The Return Part 1", ["Overture", "Second Song"])
    assert _learned(songs, _sent_as("Artist", ["Overture", "New", "Newer"], "The Return Part 2"))[0] == (
        "other_album", None)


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


@pytest.mark.parametrize("heard, song_id", [(200, 2), (205, 2), (260, None)])
def test_the_heard_length_tells_a_repeat_from_another_recording(heard, song_id):
    songs = _album(1, 10, "First", ["Overture", "Second Song", "Third Song"], durations={1: 200.0, 2: 200.0, 3: 200.0})
    plays = [Play(T, "Artist", "Second Song", "Untold"), Play(T + heard, "Artist", "Third Song", "Untold")]
    assert _learned(songs, plays)[0][1] == song_id


def test_a_live_album_or_an_album_with_one_shared_title_is_not_a_repeat():
    assert {song for _why, song in _learned(FIRST, _sent_as("Artist", ["Second Song", "Third Song"], "Live in Town"))
            } == {None}
    assert _learned(FIRST, _sent_as("Artist", ["Overture", "Unknown", "Unheard"], "Missing Album"))[0] == (
        "other_album", None)


def test_a_love_goes_to_the_song_that_was_playing():
    plays = [Play(T, "Artist", "Overture", "Other"), Play(T + 240, "Artist", "Road", "Other")]
    matcher = PlayMatcher(FIRST + OTHER)
    matches = matcher.match_plays(plays)
    assert matcher.match_love("Artist", "Overture", T + 100, plays, matches).song_id == 11
    assert matcher.match_love("Artist", "Overture", T + 260, plays, matches).evidence == "love_time"
    later = matcher.match_love("Artist", "Overture", T + 90_000, plays, matches)
    assert (later.song_id, later.candidates) == (None, (1, 11))
    assert matcher.match_love("Artist", "River", T + 90_000, plays, matches).song_id == 13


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
    assert artist_key("The Band") == artist_key("band")
    assert artist_key("The The") == "the"
