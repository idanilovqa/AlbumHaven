"""What the separation pass does with a stored bonus-only join (album_bonus_join_apply.bonus_join_steps): it joins
the bonus songs to their main album while both sides are the songs decided and no user choice of the bonus album
would be lost; a join whose main album is gone ends; songs of a join that ended go back to their own album."""
from __future__ import annotations

from music_app.services.album_bonus_join_apply import bonus_join_steps
from music_app.services.album_bonus_joins import songs_signature

MAIN, BONUS = "vessel choir::solenium", "vessel choir::solenium extras"


def _song(track_id, number, on):
    return {"track_id": track_id, "title": f"Song {track_id}", "disc_number": 1, "track_number": number,
            "duration_seconds": 200.0, "current_key": on}


def _record(**changes):
    main = [_song(1, 1, MAIN), _song(2, 2, MAIN), _song(3, 3, MAIN)]
    bonus = [_song(11, 1, BONUS), _song(12, 2, BONUS)]
    record = {"bonus_album_key": BONUS, "main_album_key": MAIN, "state": "joined", "reason": None,
              "bonus_track_ids": [11, 12], "bonus_signature": songs_signature(bonus),
              "main_signature": songs_signature(main), "main_exists": True, "bonus_songs": bonus,
              "main_songs": main, "choices_differ": False}
    return {**record, **changes}


def test_a_decided_join_moves_the_bonus_songs_onto_the_main_album():
    assert bonus_join_steps([_record()]) == [("join", BONUS, [11, 12], MAIN)]


def test_a_join_already_applied_changes_nothing():
    record = _record()
    record["bonus_songs"] = [{**song, "current_key": MAIN} for song in record["bonus_songs"]]

    assert bonus_join_steps([record]) == []


def test_differing_user_choices_keep_the_albums_apart():
    assert bonus_join_steps([_record(choices_differ=True)]) == [("apart", BONUS, "choices_differ")]


def test_songs_changed_since_the_decision_wait_for_the_next_decision():
    record = _record()
    record["main_songs"] = [{**record["main_songs"][0], "title": "Song 1 (Live)"}, *record["main_songs"][1:]]

    assert bonus_join_steps([record]) == []


def test_a_bonus_song_gone_or_on_another_album_is_not_joined():
    record = _record()
    assert bonus_join_steps([{**record, "bonus_songs": record["bonus_songs"][:1]}]) == []
    elsewhere = [record["bonus_songs"][0], {**record["bonus_songs"][1], "current_key": "vessel choir::other"}]
    assert bonus_join_steps([{**record, "bonus_songs": elsewhere}]) == []


def test_a_join_whose_main_album_is_gone_ends():
    assert bonus_join_steps([_record(main_exists=False, main_songs=[])]) == [("apart", BONUS, "album_changed")]


def test_the_songs_of_a_join_that_ended_go_back_to_their_own_album():
    record = _record(state="apart", reason="user_apart")
    record["bonus_songs"] = [{**song, "current_key": MAIN} for song in record["bonus_songs"]]

    assert bonus_join_steps([record]) == [("back", BONUS, [11, 12], MAIN)]
    assert bonus_join_steps([_record(state="apart", reason="songs_overlap")]) == []


def test_the_join_triggers_name_no_table_old_or_new():
    """In a PL/pgSQL trigger, a table alias ``old`` or ``new`` is ambiguous with the trigger's own records, and the
    statement fails at the first write."""
    import re
    from pathlib import Path

    sql = Path(__file__).resolve().parents[2].joinpath(
        "migrations", "postgres", "0484_apply_album_bonus_joins.sql").read_text(encoding="utf-8")
    assert not re.search(r"\b(?:from|join)\s+\w+\s+(?:as\s+)?(?:old|new)\b", sql, re.IGNORECASE)
