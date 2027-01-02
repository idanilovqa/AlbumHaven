"""Albums of one artist holding two discs of one release, decided on two editions of its group, both take the
earliest of those editions that holds every album's files at its disc in order, so the parts are one release's
(and ``release_part_elsewhere`` marks them). Names, ids and lengths invented."""
from __future__ import annotations

from music_app.services.musicbrainz_release_identity import align_release_parts, mark_release_parts

GROUP = "0a2e0000-0000-4000-8000-0000000000c1"
VINYL = "0a2e0000-0000-4000-8000-0000000000c2"
COMPACT_DISC = "0a2e0000-0000-4000-8000-0000000000c3"
FRONT = [("Harbour Gate", 201), ("Low Lantern", 174), ("Saltmarsh", 233)]
BACK = [("Weaver's Hour", 188), ("Iron Meadow", 246), ("Pale Ferry", 159)]
BONUS = ("Tidewater Jam", 412)


def _medium(position, songs):
    return {"position": position, "tracks": [{"position": index, "title": title, "length": length * 1000}
                                             for index, (title, length) in enumerate(songs, 1)]}


def _release(mbid, date, *media):
    return {"id": mbid, "date": date, "media": list(media)}


def _album(album_id, songs):
    return {"id": album_id, "title": f"Album {album_id}",
            "tracks": [{"id": album_id * 100 + index, "title": title, "duration_seconds": float(length),
                        "disc_number": None, "track_number": index} for index, (title, length) in enumerate(songs, 1)]}


def _result(album, release, disc):
    return {"local_album_id": album["id"], "state": "release", "release_group_mbid": GROUP, "release_mbid": release,
            "disc_position": disc, "signals": ["track_count", "track_list"],
            "edition": {"track_pairing": [{"release_disc": disc, "release_position": index}
                                          for index in range(1, len(album["tracks"]) + 1)],
                        "unpaired_release_positions": []}}


RELEASES = {VINYL: _release(VINYL, "1979", _medium(1, FRONT), _medium(2, BACK)),
            COMPACT_DISC: _release(COMPACT_DISC, "2006-03-01", _medium(1, FRONT), _medium(2, [*BACK, BONUS]))}


def test_two_discs_decided_on_two_editions_take_the_one_holding_both_and_are_parts_of_it():
    front, back = _album(900321, FRONT), _album(900322, [*BACK, BONUS])
    results = [_result(front, VINYL, 1), _result(back, COMPACT_DISC, 2)]
    align_release_parts([front, back], results, RELEASES)
    assert [result["release_mbid"] for result in results] == [COMPACT_DISC, COMPACT_DISC]
    assert [(pair["release_disc"], pair["release_position"]) for pair in results[0]["edition"]["track_pairing"]] \
        == [(1, 1), (1, 2), (1, 3)]
    mark_release_parts(results)
    assert all("release_part_elsewhere" in result["signals"] for result in results)


def test_both_editions_holding_every_part_the_earliest_wins():
    front, back = _album(900323, FRONT), _album(900324, BACK)
    results = [_result(front, COMPACT_DISC, 1), _result(back, VINYL, 2)]
    align_release_parts([front, back], results, RELEASES)
    assert [result["release_mbid"] for result in results] == [VINYL, VINYL]


def test_negative_copies_lone_discs_and_editions_holding_no_one_edition_are_left_alone():
    # Two copies of one disc are copies, not parts.
    copies = [_album(900325, FRONT), _album(900326, FRONT)]
    results = [_result(copies[0], VINYL, 1), _result(copies[1], COMPACT_DISC, 1)]
    align_release_parts(copies, results, RELEASES)
    assert [result["release_mbid"] for result in results] == [VINYL, COMPACT_DISC]
    # No edition holds both: the vinyl lacks the bonus, the disc renames a song.
    renamed = _release(COMPACT_DISC, "2006", _medium(1, [("Harbour Gate", 201), ("Low Lantern", 174),
                                                         ("Northbound", 233)]), _medium(2, [*BACK, BONUS]))
    front, back = _album(900327, FRONT), _album(900328, [*BACK, BONUS])
    results = [_result(front, VINYL, 1), _result(back, COMPACT_DISC, 2)]
    align_release_parts([front, back], results, {VINYL: RELEASES[VINYL], COMPACT_DISC: renamed})
    assert [result["release_mbid"] for result in results] == [VINYL, COMPACT_DISC]
