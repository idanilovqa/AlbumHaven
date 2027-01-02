"""An album's decisions follow their songs, and an Undo speaks for its place (no database)."""

from __future__ import annotations

from music_app.services.musicbrainz_decision_places import followed, followed_release, name_songs, wait_after_undo


def decision(track, title, proposed, *, said="undone", field="title", track_id=None, disc=1):
    return {"album_key": "ferry", "field": field, "disc_number": disc, "track_number": track, "current_value": title,
            "proposed_value": proposed, "decision": said, "local_track_id": track_id}


def song(track_id, number, title, disc=None, artist="Harbor Lights"):
    return {"track_id": track_id, "disc_number": disc, "track_number": number, "title": title, "artist": artist}


def places(decisions):
    return [(entry["disc_number"], entry["track_number"], entry["local_track_id"]) for entry in decisions]


def test_a_songs_decision_follows_its_track_to_its_new_number_also_when_two_change_places():
    stored = [decision(3, "quiet water", "Quiet Water", track_id=31), decision(4, "slow tide", "Slow Tide", track_id=41)]

    now, moved = followed(stored, [song(31, 4, "quiet water"), song(41, 3, "slow tide")])

    assert places(now) == [(1, 4, 31), (1, 3, 41)]
    assert [(change["track_number"], change["to_disc"], change["to_track"], change["track_id"]) for change in moved] == [
        (3, 1, 4, 31), (4, 1, 3, 41)]


def test_a_decision_without_a_track_is_given_one_only_where_it_cannot_be_another():
    tracks = [song(1, 1, "quiet water"), song(2, 2, "slow tide"), song(3, 2, "slow tide"), song(4, 3, "north pier")]
    stored = [decision(1, "quiet water", "Quiet Water"), decision(2, "slow tide", "Slow Tide"),
              decision(4, "north pier", "North Pier"), decision(3, "old pier", "Old Pier"),
              decision(0, "ferry", "Ferry", field="album", disc=0), decision(3, "3", "4", field="track_number")]

    now, moved = followed(stored, tracks)

    assert places(now) == [(1, 1, 1), (1, 2, None), (1, 4, None), (1, 3, None), (0, 0, None), (1, 3, None)], \
        "two tracks alike, another place, another title and an album's own field are left as they are"
    assert [change["track_id"] for change in moved] == [1]


def test_a_decision_stays_where_its_track_is_gone_or_has_no_number_and_nothing_is_stored_anew():
    stored = [decision(1, "quiet water", "Quiet Water", track_id=9), decision(2, "slow tide", "Slow Tide", track_id=2)]

    now, moved = followed(stored, [song(2, None, "slow tide")])

    assert (places(now), moved) == ([(1, 1, 9), (1, 2, 2)], [])


def test_a_disc_tag_moves_the_decisions_of_an_album_that_had_none():
    now, _moved = followed([decision(1, "quiet water", "Quiet Water", track_id=1)], [song(1, 1, "quiet water", disc=2)])

    assert places(now) == [(2, 1, 1)]


def test_a_compared_song_names_its_one_track_and_nothing_else_does():
    tracks = [song(1, 1, "quiet water"), song(2, 2, "slow tide"), song(3, 2, "slow tide"), song(4, 3, "north pier")]
    rows = [decision(1, "quiet water", "Quiet Water"), decision(3, "Harbor Lights", "Harbour Lights", field="artist"),
            decision(2, "slow tide", "Slow Tide"), decision(3, "3", "4", field="track_number"),
            decision(0, "ferry", "Ferry", field="album", disc=0)]

    name_songs(rows, tracks)

    assert [change.get("song_track_id") for change in rows] == [1, 4, None, None, None]


def row(proposed, *, title="quiet water", mode="auto", field="title", track=1):
    return {"field": field, "disc_number": 1, "track_number": track, "current_value": title, "proposed_value": proposed,
            "mode": mode}


def test_after_an_undo_another_value_for_the_same_place_waits_and_the_undone_one_stays_automatic():
    rows = [row("Quiet Water"), row("Quiet Water (live)"), row("Still Water", mode="review"),
            row("Quiet Water (live)", title="Quiet Waters"), row("Quiet Water (live)", track=2), row("X", field="artist")]

    wait_after_undo(rows, [decision(1, "quiet water", "Quiet Water"),
                           decision(2, "quiet water", "Quiet Water", said="approved")])

    assert [(entry["mode"], entry.get("after_undo", False)) for entry in rows] == [
        ("auto", False), ("review", True), ("review", True),
        ("auto", False),  # the user's tag is another now
        ("auto", False), ("auto", False)]


def test_a_decision_about_a_proposed_release_follows_it_to_another_current_release_and_no_other_does():
    def about(proposed, current="Slate Songs"):
        return {"album_key": "harbor", "field": "release", "disc_number": 0, "track_number": 0, "current_value": current,
                "proposed_value": proposed, "decision": "approved", "local_track_id": None}
    rows = [{"field": "release", "kind": "sound_release", "current_value": "", "proposed_value": "group"},
            {"field": "release", "kind": "research_release", "current_value": "", "proposed_value": "exact"}]

    moved = followed_release(rows, [about("exact"), about("exact", ""), about("earlier"), about("group")])

    assert [(entry["proposed_value"], entry["current_value"], entry["to_current"]) for entry in moved] == [
        ("exact", "Slate Songs", "")]
    assert followed_release(rows[:1], [about("exact")]) == []


def test_an_undone_recording_or_composer_follows_its_song_to_its_new_number():
    """Its value in the file is on no compared track: the one track at its place names it."""
    stored = [decision(3, "", "Ada North", field="composer"), decision(3, "old", "new", field="recording_id")]
    before = [song(31, 3, "quiet water"), song(41, 4, "slow tide")]
    named, _moved = followed(stored, before)
    assert places(named) == [(1, 3, 31), (1, 3, 31)]

    now, _moved = followed(named, [song(31, 4, "quiet water"), song(41, 3, "slow tide")])
    assert places(now) == [(1, 4, 31), (1, 4, 31)]
    rows = [{**{key: change[key] for key in ("field", "disc_number", "track_number", "current_value")},
             "proposed_value": value, "mode": "auto"} for change, value in zip(now, ("Ada North", "another"))]
    wait_after_undo(rows, now)
    assert [(row["mode"], row.get("after_undo", False)) for row in rows] == [("auto", False), ("review", True)], \
        "the undone change stays undone, and another value there waits"
