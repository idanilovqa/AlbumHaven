"""Two albums of one artist each holding part of one release (its two discs, or two runs of one disc) are
both marked ``release_part_elsewhere``, so the two halves can be shown together; no mark when one album
holds the release whole or the parts overlap (copies). Names invented."""
from __future__ import annotations

from music_app.services.musicbrainz_release_identity import mark_release_parts

RELEASE = "0a2e0000-0000-4000-8000-0000000000a1"


def _album(album_id, positions, *, release=RELEASE, disc=None, unpaired=()):
    return {"local_album_id": album_id, "state": "release", "release_mbid": release, "disc_position": disc,
            "signals": ["track_list"],
            "edition": {"track_pairing": [{"release_disc": d, "release_position": p} for d, p in positions],
                        "unpaired_release_positions": [{"release_disc": d, "release_position": p}
                                                       for d, p in unpaired]}}


def test_two_discs_of_one_release_held_by_two_albums_are_marked_as_parts_of_it():
    first = _album(1, [(1, 1), (1, 2)], disc=1)
    second = _album(2, [(2, 1), (2, 2)], disc=2)
    mark_release_parts([first, second])
    assert "release_part_elsewhere" in first["signals"] and "release_part_elsewhere" in second["signals"]
    assert first["signals"] == sorted(first["signals"])


def test_two_runs_of_one_disc_are_parts_too():
    first = _album(1, [(1, 1), (1, 2)], unpaired=[(1, 3), (1, 4)])
    second = _album(2, [(1, 3), (1, 4)], unpaired=[(1, 1), (1, 2)])
    mark_release_parts([first, second])
    assert all("release_part_elsewhere" in album["signals"] for album in (first, second))


def test_negative_a_lone_disc_copies_a_whole_holder_or_another_release_mark_nothing():
    lone = _album(1, [(2, 1), (2, 2)], disc=2)
    mark_release_parts([lone])
    assert "release_part_elsewhere" not in lone["signals"]
    copies = [_album(1, [(1, 1), (1, 2)]), _album(2, [(1, 1), (1, 2)])]
    mark_release_parts(copies)
    assert not any("release_part_elsewhere" in album["signals"] for album in copies)
    whole = _album(3, [(1, 1), (1, 2), (2, 1), (2, 2)])
    parts = [_album(1, [(1, 1), (1, 2)], disc=1), _album(2, [(2, 1), (2, 2)], disc=2), whole]
    mark_release_parts(parts)
    assert not any("release_part_elsewhere" in album["signals"] for album in parts)
    other = [_album(1, [(1, 1)], disc=1), _album(2, [(2, 1)], disc=2, release="0a2e0000-0000-4000-8000-0000000000b2")]
    mark_release_parts(other)
    assert not any("release_part_elsewhere" in album["signals"] for album in other)
