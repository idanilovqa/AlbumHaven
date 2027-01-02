"""What the separation pass does with a stored bonus-only join (album_bonus_join_apply.bonus_join_steps): it joins
the bonus songs to their main album while both sides are the songs decided and no user choice of either album
would be lost; an applied join stands while its main album holds a song of its own, and follows the main album when
all its songs are on one other album; one whose main album is split, gone or holds none ends, and its songs go back
to their own album unless their album tag names the album they are on;
the songs of a join the user took apart go back."""
from __future__ import annotations

import pytest

from music_app.services.album_bonus_join_apply import Step, bonus_join_steps, songs_text
from music_app.services.album_bonus_joins import set_joined_aside, songs_signature

MAIN, BONUS = "vessel choir::solenium", "vessel choir::solenium extras"


def _song(track_id, number, on, **more):
    return {"track_id": track_id, "title": f"Song {track_id}", "disc_number": 1, "track_number": number,
            "duration_seconds": 200.0, "current_key": on, "current_album_id": 7 if on == MAIN else 8,
            "tag_names_album": False, **more}


def _record(**changes):
    main = [_song(1, 1, MAIN), _song(2, 2, MAIN), _song(3, 3, MAIN)]
    bonus = [_song(11, 1, BONUS), _song(12, 2, BONUS)]
    record = {"bonus_album_key": BONUS, "main_album_key": MAIN, "state": "joined", "reason": None, "applied": False,
              "bonus_track_ids": [11, 12], "bonus_signature": songs_signature(bonus),
              "main_signature": songs_signature(main), "main_exists": True, "main_own_live": True,
              "bonus_exists": True, "bonus_songs": bonus, "main_songs": main, "choices_differ": False,
              "joined_row_id": 7, "main_album_id": 7, "bonus_album_id": 8}
    return {**record, **changes}


def _applied(on=MAIN, row=None, **changes):
    """An applied join with its bonus songs on the album ``on``: the joined album's row (7) when that is the main
    album, or when ``row`` says the row was re-keyed in place; else another album's row (9)."""
    record = _record(applied=True, **changes)
    row = row or (7 if on == MAIN else 9)
    record["bonus_songs"] = [{**song, "current_key": on, "current_album_id": row, **changes.get("song", {})}
                             for song in record["bonus_songs"]]
    return record


def test_bonus_songs_the_folder_rule_put_on_a_part_album_of_the_main_album_go_onto_it_again():
    """The folder rule once made the joined songs' folder a part album of the main album. The join stands: they go
    back onto the main album, with no Log History line. A part album of another album is none of this join's."""
    from music_app.services.album_bonus_join_apply import _history_entry

    split = _applied(on=f"{MAIN}::part::0123456789ab", row=9)
    (step,) = bonus_join_steps([split])
    assert step == Step("again", BONUS, (11, 12))
    assert _history_entry(step, split) is None
    elsewhere = _applied(on=f"{BONUS}::part::0123456789ab", row=9)
    assert bonus_join_steps([elsewhere]) == [Step("end", BONUS, (), "album_changed")]


def test_a_decided_join_moves_the_bonus_songs_onto_the_main_album():
    assert bonus_join_steps([_record()]) == [Step("join", BONUS, (11, 12))]


def test_an_applied_join_stands_while_its_main_album_holds_a_song_of_its_own():
    assert bonus_join_steps([_applied()]) == []
    # Its songs changed since: an applied join is not decided again, so it stands all the same.
    assert bonus_join_steps([_applied(main_signature="other")]) == []


def test_bonus_songs_a_scan_put_back_on_their_own_album_go_onto_the_main_album_again():
    """A scan that read its files before the join was applied groups them by their tags. The join stands: the songs
    go back onto the main album, with no second Log History line."""
    from music_app.services.album_bonus_join_apply import _history_entry

    regrouped = _applied(on=BONUS, row=8)
    (step,) = bonus_join_steps([regrouped])
    assert step == Step("again", BONUS, (11, 12))
    assert _history_entry(step, regrouped) is None
    # Only one of them was put back: that one goes.
    partly = _applied()
    partly["bonus_songs"][1].update(current_key=BONUS, current_album_id=8)
    assert bonus_join_steps([partly]) == [Step("again", BONUS, (12,))]
    # Taken apart by the user, they stay where they are.
    assert bonus_join_steps([_applied(on=BONUS, row=8, state="apart", reason="user_apart")]) == [
        Step("back", BONUS, ())]


def test_a_join_whose_songs_the_scan_already_put_back_ends_with_a_log_line_that_says_why():
    """The scan that finds the main album renamed, or its files gone, puts the bonus songs on their own album
    itself: the join ends, and Log History says they are back and why."""
    renamed = _applied(on=BONUS, row=8, main_exists=False, main_songs=[], main_own_live=False, **_NAMES)
    step, entry = _line(renamed)
    assert step == Step("end", BONUS, (), "album_changed")
    assert entry["count"] == 2 and entry["message"] == (
        "The bonus songs of Solenium Extras are on their own album again: Solenium was renamed or removed."
        " No file was moved.")
    step, entry = _line(_applied(on=BONUS, row=8, main_own_live=False, **_NAMES))
    assert step == Step("end", BONUS, (), "album_changed")
    assert "on their own album again: the files of Solenium are gone." in entry["message"]


def test_differing_user_choices_leave_the_join_decided_and_not_applied():
    assert bonus_join_steps([_record(choices_differ=True)]) == []


def test_songs_changed_since_the_decision_wait_for_the_next_decision():
    record = _record()
    record["main_songs"] = [{**record["main_songs"][0], "title": "Song 1 (Live)"}, *record["main_songs"][1:]]

    assert bonus_join_steps([record]) == []


def test_a_bonus_song_gone_or_on_another_album_is_not_joined():
    record = _record()
    assert bonus_join_steps([{**record, "bonus_songs": record["bonus_songs"][:1]}]) == []
    elsewhere = [record["bonus_songs"][0], {**record["bonus_songs"][1], "current_key": "vessel choir::other"}]
    assert bonus_join_steps([{**record, "bonus_songs": elsewhere}]) == []


def test_a_join_never_applied_whose_main_album_is_gone_ends():
    assert bonus_join_steps([_record(main_exists=False, main_songs=[])]) == [
        Step("apart", BONUS, (), "album_changed")]


def test_an_applied_join_whose_main_album_is_gone_ends_and_its_songs_go_back():
    """The main album re-keyed in place: the songs are on another key and their tags still name the bonus album."""
    renamed = "vessel choir::solenium (remaster)"
    assert bonus_join_steps([_applied(on=renamed, row=7, main_exists=False)]) == [
        Step("end", BONUS, (11, 12), "album_changed")]


NEW = "vessel choir::solenium harbour"


def _renamed(on=MAIN, row=None, *, target=None, **changes):
    """An applied join whose main album's songs all left for the album ``target``; the bonus songs are on ``on``."""
    return {**_applied(on=on, row=row, main_own_live=False, main_songs=[], bonus_disc=2, main_track_ids=[1, 2, 3],
                       main_own_ids=[], **changes),
            "renamed_to": {"album_id": 9, "album_key": NEW, "other_songs": [], "joined_discs": [], **(target or {})}}


def test_a_join_follows_its_main_album_to_the_one_album_all_its_songs_are_on():
    from music_app.services.album_bonus_join_apply import _history_entry

    follow = Step("follow", BONUS, (11, 12), target_key=NEW)
    assert bonus_join_steps([_renamed()]) == [follow]
    assert bonus_join_steps([_renamed(on=BONUS, row=8)]) == [follow], "a scan put them on their own album meanwhile"
    # The row re-keyed in place, or the bonus files given the new title too: they are there already.
    assert bonus_join_steps([_renamed(on=NEW, row=7, main_exists=False)]) == [Step("follow", BONUS, (), target_key=NEW)]
    assert bonus_join_steps([_renamed(on=NEW, row=9, song={"tag_names_album": True})]) == [
        Step("follow", BONUS, (), target_key=NEW)]
    assert _history_entry(follow, _renamed()) is None, "the join's own entry stands"


def test_a_join_ends_where_the_album_its_main_album_went_to_contradicts_it():
    def other(title, disc, number):
        return {"other_songs": [{"title": title, "disc_number": disc, "track_number": number}]}

    ended = [Step("end", BONUS, (11, 12), "album_changed")]
    assert bonus_join_steps([_renamed(target={"joined_discs": [2]})]) == ended, "a disc 2 joined there already"
    assert bonus_join_steps([_renamed(target=other("Another", 2, 1))]) == ended, "a disc 2 of its own"
    assert bonus_join_steps([_renamed(target=other("song 11", 1, 9))]) == ended, "one of the bonus songs"
    (follow,) = bonus_join_steps([_renamed(target={**other("Another", 1, 1), "joined_discs": [3]})])
    assert follow.kind == "follow"
    # Loose bonus songs number on: another song at the place of one contradicts, one elsewhere does not.
    loose = {**_renamed(target=other("Another", None, 2)), "bonus_disc": None}
    assert bonus_join_steps([loose]) == ended
    assert bonus_join_steps([{**_renamed(target=other("Another", 1, 9)), "bonus_disc": None}])[0].kind == "follow"
    # Two main albums that became one, each with a disc 2: the first keeps its place.
    second = {**_renamed(), "bonus_album_key": BONUS + " ii"}
    assert [step.kind for step in bonus_join_steps([_renamed(), second])] == ["follow", "end"]


def test_a_rename_never_joins_again_what_the_user_took_apart_and_no_target_is_no_guess():
    assert [step.kind for step in bonus_join_steps([_renamed(state="apart", reason="user_apart")])] == ["back"]
    split = _renamed()
    del split["renamed_to"]
    assert bonus_join_steps([split]) == [Step("end", BONUS, (11, 12), "album_changed")]


def test_a_join_names_its_main_albums_own_songs_when_it_is_applied_and_when_songs_were_added():
    from music_app.services.album_bonus_join_apply import _own_songs_to_name

    def named(record):
        return _own_songs_to_name({BONUS: record}, bonus_join_steps([record]))

    all_songs = [{"bonus_album_key": BONUS, "track_ids": [1, 2, 3]}]
    assert named({**_record(), "main_own_ids": [1, 2, 3]}) == all_songs
    assert named({**_applied(), "main_own_ids": [1, 2, 3]}) == all_songs, "none named, and still the songs decided"
    changed = _applied(main_signature="other")
    assert named({**changed, "main_own_ids": [1, 2, 3]}) == [], "changed since: not known, so not named"
    assert named({**_applied(), "main_own_ids": [1, 2, 3], "main_track_ids": [1, 2]}) == all_songs
    assert named({**_applied(), "main_own_ids": [1, 2], "main_track_ids": [1, 2, 3]}) == [], "one left: still named"
    assert named({**_applied(state="apart", reason="user_apart"), "main_own_ids": [1, 2, 3]}) == []


def test_songs_whose_album_tag_names_the_album_they_are_on_stay_there():
    """Edit Tags renamed the joined album: the bonus songs were retagged with it and are that album's songs now."""
    record = _applied(on="vessel choir::solenium ii", main_exists=False, song={"tag_names_album": True})

    assert bonus_join_steps([record]) == [Step("end", BONUS, (), "album_changed")]


def test_an_applied_join_whose_main_album_holds_none_of_its_own_songs_ends():
    """The main album's own files are gone: the bonus songs are their own album again."""
    assert bonus_join_steps([_applied(main_own_live=False)]) == [Step("end", BONUS, (11, 12), "album_changed")]


def test_the_songs_of_a_join_the_user_took_apart_go_back_to_their_own_album():
    assert bonus_join_steps([_applied(state="apart", reason="user_apart")]) == [Step("back", BONUS, (11, 12))]
    assert bonus_join_steps([_record(state="apart", reason="songs_overlap")]) == []


THIRD = "vessel choir::another album"


def test_an_applied_join_none_of_whose_songs_is_on_the_main_album_ends():
    """The main album still holds its own songs, but the bonus songs left it: retagged to a third album, or their
    files deleted. The join is over, so the emptied bonus album and the carried rating do not stay behind."""
    retagged = _applied(on=THIRD, song={"tag_names_album": True})
    assert bonus_join_steps([retagged]) == [Step("end", BONUS, (), "album_changed")]
    deleted = _applied()
    deleted["bonus_songs"] = []
    assert bonus_join_steps([deleted]) == [Step("end", BONUS, (), "album_changed")]
    # One bonus song still on the main album: the join stands.
    partly = _applied()
    partly["bonus_songs"][0].update(current_key=THIRD, tag_names_album=True)
    assert bonus_join_steps([partly]) == []


def test_songs_put_on_a_third_album_stay_there_when_the_join_ends_and_the_line_does_not_blame_missing_files():
    """Something other than the join put the bonus songs on a third album (the user's Edit Tags move, whatever
    their stored album tag says yet): the join ends, the songs stay where they were put, and Log History names
    that album instead of saying the main album's files are gone."""
    from music_app.services.album_bonus_join_apply import _history_entry

    moved = _applied(on=THIRD, song={"current_title": "Another Album", "path": "/music/a.flac"},
                     id=7, bonus_title="Solenium Extras", main_title="Solenium", main_shown=None)
    (step,) = bonus_join_steps([moved])
    assert step == Step("end", BONUS, (), "album_changed")
    message = _history_entry(step, moved)["message"]
    assert "are gone" not in message and "renamed or removed" not in message
    assert "Another Album" in message and message.endswith("No file was moved.")


def test_a_join_taken_apart_after_its_main_album_got_another_key_gives_the_songs_back():
    """The main album was re-keyed and the pass has not ended the join yet: the songs are on the album under its
    new key, and the user's Undo still gives them back."""
    rekeyed = _applied(on=MAIN + " (canonical)", row=7, state="apart", reason="user_apart", main_exists=False)
    assert bonus_join_steps([rekeyed]) == [Step("back", BONUS, (11, 12))]


def test_a_song_on_another_albums_row_is_never_moved_whatever_became_of_the_main_album():
    """The one rule: a step moves only songs on the joined album's row. With the main album's key gone too (renamed
    or removed), a song the user put on a third album stays there, on Undo and when the pass ends the join."""
    for main_exists in (True, False):
        ended = _applied(on=THIRD, main_exists=main_exists)
        assert bonus_join_steps([ended]) == [Step("end", BONUS, (), "album_changed")]
        undone = _applied(on=THIRD, main_exists=main_exists, state="apart", reason="user_apart")
        assert bonus_join_steps([undone]) == [Step("back", BONUS, ())]
    # One song on the joined row (re-keyed in place), one on a third album: only the first goes back.
    mixed = _applied(on=MAIN + " (canonical)", row=7, main_exists=False)
    mixed["bonus_songs"][1].update(current_key=THIRD, current_album_id=9)
    assert bonus_join_steps([mixed]) == [Step("end", BONUS, (11,), "album_changed")]


def test_an_emptied_bonus_album_gives_its_ratings_to_the_one_album_its_songs_are_on_or_keeps_its_row():
    """The rating rule: the bonus album's row keeps what it holds while a song is on it; left without songs, it is
    retired into the one album all its songs are on, kept when they are on several, and retired alone only when
    none of its songs exists any more."""
    from music_app.services.album_bonus_join_apply import _left_empty

    end = Step("end", BONUS, (), "album_changed")
    assert _left_empty(_applied(on=THIRD), end) == [(8, 9), (7, None)], "all on one album: its ratings follow"
    several = _applied(on=THIRD)
    several["bonus_songs"][1].update(current_key="vessel choir::fourth", current_album_id=10)
    assert _left_empty(several, end) == [(7, None)], "on several albums: the row is kept"
    assert _left_empty({**_applied(), "bonus_songs": []}, end) == [(8, None), (7, None)]
    assert _left_empty(_applied(), Step("end", BONUS, (11, 12), "album_changed")) == [(7, None)], "it has songs again"
    assert _left_empty(_applied(), end) == [(8, 7), (7, None)], "still on the joined album: its ratings go there"


def _line(record):
    from music_app.services.album_bonus_join_apply import _history_entry

    (step,) = bonus_join_steps([record])
    return step, _history_entry(step, record)


_NAMES = {"id": 7, "bonus_title": "Solenium Extras", "main_title": "Solenium", "main_shown": None}


@pytest.mark.parametrize("title, edition, disc_of_release, joined, ended, songs", [
    ("Solenium (CD 2)", None, True, "Disc joined to album", "Disc no longer joined", "songs"),
    ("Solenium Extras", None, False, "Bonus songs joined to album", "Bonus songs no longer joined", "bonus songs"),
    # A disc of the release that its own title or edition tag calls a bonus stays the album's bonus songs.
    ("Solenium (Bonus Disc)", None, True, "Bonus songs joined to album", "Bonus songs no longer joined", "bonus songs"),
    ("Solenium", "Bonus Disc", True, "Bonus songs joined to album", "Bonus songs no longer joined", "bonus songs"),
    # Without a bonus name, songs that are no whole disc of the release are bonus songs too.
    ("Solenium (CD 2)", None, False, "Bonus songs joined to album", "Bonus songs no longer joined", "bonus songs"),
], ids=["a full disc", "bonus songs", "a bonus disc by its title", "a bonus disc by its edition", "part of a disc"])
def test_log_history_calls_a_full_disc_a_disc_and_bonus_songs_bonus_songs(
        title, edition, disc_of_release, joined, ended, songs):
    from music_app.services.musicbrainz_history_undo import _taken_apart_message

    names = {**_NAMES, "bonus_title": title, "bonus_edition": edition, "disc_of_release": disc_of_release}
    _step, entry = _line(_record(**names))
    assert (entry["action"], entry["message"]) == (joined, f"2 {songs} of {title} joined Solenium. No file was moved.")
    _step, entry = _line(_applied(on=BONUS, row=8, main_exists=False, main_songs=[], main_own_live=False, **names))
    assert entry["action"] == ended
    assert entry["message"].startswith(f"The {songs} of {title} are on their own album again")
    undone = _taken_apart_message(title, 2, "Solenium", full_disc=songs == "songs")
    assert undone.startswith(f"2 {songs} are on {title} again")


def test_the_files_of_a_join_are_named_in_the_order_of_their_songs():
    """Their track ids follow the order a scan stored the files in, which need not be that of the songs."""
    songs = [_song(11, 5, BONUS, path="/music/extras/05.mp3"), _song(12, 4, BONUS, path="/music/extras/04.mp3"),
             _song(13, 1, BONUS, disc_number=2, path="/music/extras/01.mp3")]
    _step, entry = _line(_record(bonus_songs=songs, bonus_track_ids=[11, 12, 13],
                                 bonus_signature=songs_signature(songs), **_NAMES))
    assert entry["file_names"] == ["04.mp3", "05.mp3", "01.mp3"]


def test_songs_left_on_the_joined_album_without_their_own_album_are_not_said_to_have_left_it():
    """The bonus album's row is gone and the join ends: the songs stay on the joined album, and the line says so."""
    stay = _applied(main_own_live=False, bonus_exists=False, song={"current_title": "Solenium"}, **_NAMES)
    step, entry = _line(stay)
    assert step == Step("end", BONUS, (), "album_changed")
    assert "no longer of Solenium" not in entry["message"] and "stay" in entry["message"]


def test_a_join_that_ends_with_one_song_back_and_one_staying_elsewhere_counts_only_the_song_that_came_back():
    mixed = _applied(on=MAIN + " (canonical)", row=7, main_exists=False, main_songs=[],
                     song={"path": "/music/extras/01.flac"}, **_NAMES)
    mixed["bonus_songs"][1].update(current_key=THIRD, current_album_id=9, current_title="Another Album",
                                   path="/music/another/02.flac")
    step, entry = _line(mixed)
    assert step.track_ids == (11,)
    assert entry["count"] == 1 and entry["file_names"] == ["01.flac"]
    assert entry["message"].startswith("1 bonus song of Solenium Extras is on its own album again")
    assert "Another Album" in entry["message"]


def test_a_join_taken_apart_is_no_longer_applied_even_when_no_song_moves():
    """Undo of a join whose songs already left the main album, or whose bonus album row is gone: no song goes
    back, and the record still stops being applied (its carried rating leaves the main album)."""
    assert bonus_join_steps([_applied(on=THIRD, state="apart", reason="user_apart")]) == [Step("back", BONUS, ())]
    # Without the bonus album's row there is no album to go back to.
    assert bonus_join_steps([_applied(state="apart", reason="user_apart", bonus_exists=False)]) == [
        Step("back", BONUS, ())]


def test_one_song_is_one_bonus_song():
    assert (songs_text(1), songs_text(2)) == ("1 bonus song", "2 bonus songs")


def test_a_main_album_left_with_only_its_joined_songs_keeps_them_for_the_matcher():
    """Its own files gone, nothing is set aside: the matcher is never handed an album without tracks."""
    albums = [{"id": 5, "tracks": [{"id": 11}, {"id": 12}], "bonus_joins": [{"track_ids": [11, 12]}]},
              {"id": 6, "tracks": [{"id": 1}, {"id": 11}], "bonus_joins": [{"track_ids": [11]}]}]

    aside = set_joined_aside(albums)

    assert [track["id"] for track in albums[0]["tracks"]] == [11, 12] and 5 not in aside
    assert [track["id"] for track in albums[1]["tracks"]] == [1] and [song["id"] for song in aside[6][0]] == [11]


def test_the_join_triggers_name_no_table_old_or_new():
    """In a PL/pgSQL trigger, a table alias ``old`` or ``new`` is ambiguous with the trigger's own records, and the
    statement fails at the first write."""
    import re
    from pathlib import Path

    sql = Path(__file__).resolve().parents[2].joinpath(
        "migrations", "postgres", "0484_apply_album_bonus_joins.sql").read_text(encoding="utf-8")
    assert not re.search(r"\b(?:from|join)\s+\w+\s+(?:as\s+)?(?:old|new)\b", sql, re.IGNORECASE)


def test_of_two_joins_of_the_same_songs_the_later_one_stands():
    """The songs were joined as one album and again under another title. The earlier join ends without moving a song
    and without a Log History line; one that names a song more, or belongs to another main album, stays."""
    from datetime import datetime, timedelta, timezone

    from music_app.services.album_bonus_join_apply import _history_entry

    first = datetime(2026, 1, 1, tzinfo=timezone.utc)
    earlier = _applied(id=1, applied_at=first, bonus_album_key=f"{MAIN}::part::0123456789ab")
    later = _applied(id=2, applied_at=first + timedelta(days=1))
    ended = Step("superseded", earlier["bonus_album_key"], (), "album_changed")

    assert bonus_join_steps([earlier, later]) == bonus_join_steps([later, earlier]) == [ended]
    assert _history_entry(ended, earlier) is None
    assert bonus_join_steps([earlier, _record(id=2)]) == [ended, Step("join", BONUS, (11, 12))], "joined by this pass"
    assert bonus_join_steps([earlier, {**later, "state": "apart", "reason": "user_apart"}]) == [
        ended, Step("back", BONUS, (11, 12))], "taken apart by the user: the earlier join does not keep the songs"
    assert bonus_join_steps([earlier, {**later, "bonus_track_ids": [11]}]) == []
    assert bonus_join_steps([earlier, {**later, "main_album_key": "vessel choir::tidal glass"}]) == []
