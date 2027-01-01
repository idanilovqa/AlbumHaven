"""One real play is counted once, whichever of foobar2000, Last.fm and Album Haven saw it."""
from __future__ import annotations

from music_app.services.play_reconciliation import OtherPlay, RecordingPlays, reconcile

T = 1_700_000_000
SONG = 240.0


def one(**plays):
    return reconcile({"song": RecordingPlays(duration=SONG, **plays)})["song"]


def scrobbles(*times):
    return [OtherPlay(("lastfm", time), time) for time in times]


def test_a_play_both_saw_is_one_play_and_a_play_only_foobar_saw_is_added():
    result = one(foobar={"a": T + 5, "b": T + 9000}, foobar_count=2, lastfm=scrobbles(T))
    assert result.lastfm["a"].other == ("lastfm", T) and "b" not in result.lastfm
    assert (result.foobar_plays, result.shared, result.only_foobar, result.undated) == (2, 1, 1, 0)


def test_the_closest_play_wins_and_each_play_pairs_once():
    result = one(foobar={"a": T, "b": T + 100}, foobar_count=2, lastfm=scrobbles(T + 90))
    assert set(result.lastfm) == {"b"} and result.only_foobar == 1


def test_a_song_played_twice_in_a_row_is_two_plays():
    result = one(foobar={"a": T, "b": T + 240}, foobar_count=2, lastfm=scrobbles(T, T + 240))
    assert (result.shared, result.only_foobar) == (2, 0)
    twice = one(foobar={"a": T, "b": T + 240}, foobar_count=2, lastfm=scrobbles(T))
    assert (twice.shared, twice.only_foobar) == (1, 1)


def test_starts_too_close_to_be_two_plays_are_one_play():
    # The clocks disagree by more than two minutes, but the song could not have finished in between.
    result = one(foobar={"a": T + 140}, foobar_count=1, lastfm=scrobbles(T))
    assert (result.shared, result.only_foobar, result.uncertain) == (1, 0, 0)


def test_a_pair_that_may_be_one_play_is_counted_once_and_marked():
    result = one(foobar={"a": T + 200}, foobar_count=1, lastfm=scrobbles(T))
    assert (result.shared, result.only_foobar, result.uncertain) == (1, 0, 1)
    assert result.lastfm["a"].uncertain
    apart = one(foobar={"a": T + 230}, foobar_count=1, lastfm=scrobbles(T))
    assert (apart.shared, apart.only_foobar) == (0, 1)


def test_a_wrong_hour_is_believed_for_three_songs_in_order_and_not_for_one():
    hour = 3600
    sitting = {name: RecordingPlays(duration=SONG, foobar={name: T + index * 250}, foobar_count=1,
                                    lastfm=scrobbles(T + index * 250 + 2 * hour))
               for index, name in enumerate("abc")}
    assert all(result.only_foobar == 0 and result.shared == 1 for result in reconcile(sitting).values())
    assert all(result.only_foobar == 1 for result in reconcile(dict(list(sitting.items())[:2])).values())
    out_of_order = dict(sitting)
    out_of_order["c"] = RecordingPlays(duration=SONG, foobar={"c": T + 500}, foobar_count=1,
                                       lastfm=scrobbles(T - 100 + 2 * hour))
    assert all(result.only_foobar == 1 for result in reconcile(out_of_order).values())
    # Compared alone later, a song keeps the pair its sitting proved, while that Last.fm play is still there.
    alone = RecordingPlays(duration=SONG, foobar={"a": T}, foobar_count=1, lastfm=scrobbles(T + 2 * hour),
                           kept={"a": ("lastfm", T + 2 * hour), "gone": ("lastfm", T + 2 * hour)})
    [result] = reconcile({"a": alone}).values()
    assert (result.shared, result.only_foobar) == (1, 0)
    [result] = reconcile({"a": RecordingPlays(duration=SONG, foobar={"a": T}, foobar_count=1,
                                              kept={"a": ("lastfm", T + 2 * hour)})}).values()
    assert (result.shared, result.only_foobar) == (0, 1)


def test_undated_plays_use_the_larger_number_inside_the_played_range_and_add_plays_outside_it():
    result = one(foobar={"a": T}, foobar_count=5, first_played=T - 1000, last_played=T,
                 lastfm=scrobbles(T, T - 500, T - 800, T + 50_000))
    # Four without a time; Last.fm saw two more inside the range, so two are foobar2000's alone.
    assert (result.foobar_plays, result.undated, result.shared, result.only_foobar) == (5, 4, 1, 2)
    fewer = one(foobar={}, foobar_count=2, first_played=T - 1000, last_played=T, lastfm=scrobbles(T - 1, T - 2, T - 3))
    assert (fewer.undated, fewer.only_foobar) == (2, 0)


def test_a_time_learned_later_never_raises_the_total():
    before = one(foobar={}, foobar_count=3, first_played=T, last_played=T + 900)
    after = one(foobar={"a": T + 900}, foobar_count=3, first_played=T, last_played=T + 900)
    assert before.only_foobar == after.only_foobar == 3 and (before.undated, after.undated) == (3, 2)


def test_more_exact_times_than_the_counter_all_count():
    assert one(foobar={"a": T, "b": T + 9000}, foobar_count=1).foobar_plays == 2


def test_a_play_album_haven_wrote_into_foobar_is_not_a_foobar_play():
    result = one(foobar={"own": T, "echo": T + 5000}, echoes=frozenset({"echo"}), foobar_count=2,
                 listens=[OtherPlay(7, T + 5000)], counted_listens=frozenset({7}))
    assert (result.foobar_plays, result.only_foobar, result.shared, result.undated) == (1, 1, 0, 0)
    assert result.listens == {}


def test_a_foobar_play_album_haven_also_saw_is_shared():
    result = one(foobar={"a": T + 30}, foobar_count=1, listens=[OtherPlay(7, T)])
    assert result.listens["a"].other == 7 and (result.shared, result.only_foobar) == (1, 0)


def test_the_answer_does_not_depend_on_the_order_plays_are_given_in():
    forward = one(foobar={"a": T, "b": T + 300, "c": T + 9000}, foobar_count=3, lastfm=scrobbles(T + 2, T + 301))
    backward = one(foobar={"c": T + 9000, "b": T + 300, "a": T}, foobar_count=3, lastfm=scrobbles(T + 301, T + 2))
    assert forward == backward
