"""Combine for the albums of one edition.

Two or more of the library's albums hold the discs of one edition no album holds whole ("MBID: Edition split
across albums"). Combine keeps one album's folder, moves the other albums' files into it named with their disc,
and writes the edition's title, disc number and disc count into every file, so they become one album. Two halves
of one disc become that disc, each track numbered by its paired place on the release.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from music_app.services.album_folder_combine import AlbumCombineConflict, plan_edition_combine

EDITION = {"edition_ref": "mb:release-1", "title": "Tidal Atlas", "total_discs": 2,
           "discs": [{"album_key": "harbor field::tidal atlas (cd 1)", "disc_number": 1},
                     {"album_key": "harbor field::tidal atlas (cd 2)", "disc_number": 2}]}


def _folder(tmp_path: Path, album_key: str, name: str, titles: list[str], disc: int = 1) -> dict:
    """One folder_review_for row: the album's folder, its tracks, and its album's disc in the edition."""
    folder = tmp_path / "Harbor Field" / name
    folder.mkdir(parents=True)
    tracks = []
    for number, title in enumerate(titles, 1):
        path = folder / f"{number:02d} - {title}.flac"
        path.write_bytes(b"x")
        tracks.append({"path": str(path), "title": title, "track_number": number, "disc_number": 1,
                       "album": name.split(" - ", 1)[1]})
    return {"album_key": album_key, "album_title": name.split(" - ", 1)[1], "disc_number": disc,
            "folder_path": str(folder), "tracks": tracks}


def _members(tmp_path):
    return [_folder(tmp_path, "harbor field::tidal atlas (cd 1)", "2011 - Tidal Atlas (CD 1)",
                    ["North Shore", "Salt Wind"]),
            _folder(tmp_path, "harbor field::tidal atlas (cd 2)", "2011 - Tidal Atlas (CD 2)",
                    ["South Reef", "Undertow"], disc=2)]


def test_the_other_albums_files_move_into_the_kept_folder_named_with_their_disc(tmp_path):
    members = _members(tmp_path)
    plan = plan_edition_combine(members, keep_index=0, edition=EDITION)
    kept = Path(members[0]["folder_path"])
    assert [Path(target).name for _source, target in plan.moves] == ["2-01 - South Reef.flac", "2-02 - Undertow.flac"]
    assert {Path(target).parent for _source, target in plan.moves} == {kept}


def test_every_file_takes_the_editions_title_disc_and_disc_count(tmp_path):
    members = _members(tmp_path)
    plan = plan_edition_combine(members, keep_index=0, edition=EDITION)
    writes = {Path(path).name: values for path, values in plan.tag_writes.items()}
    assert writes == {
        "01 - North Shore.flac": {"album": "Tidal Atlas", "disc_number": 1, "total_discs": 2},
        "02 - Salt Wind.flac": {"album": "Tidal Atlas", "disc_number": 1, "total_discs": 2},
        "2-01 - South Reef.flac": {"album": "Tidal Atlas", "disc_number": 2, "total_discs": 2},
        "2-02 - Undertow.flac": {"album": "Tidal Atlas", "disc_number": 2, "total_discs": 2},
    }


def test_keeping_the_second_disc_folder_names_the_first_discs_files_with_disc_one(tmp_path):
    members = _members(tmp_path)
    plan = plan_edition_combine(members, keep_index=1, edition=EDITION)
    assert [Path(target).name for _source, target in plan.moves] == ["1-01 - North Shore.flac", "1-02 - Salt Wind.flac"]


@pytest.mark.parametrize("change", ["missing-member", "other-disc-count", "unknown-key"])
def test_a_listing_that_no_longer_matches_the_edition_moves_nothing(tmp_path, change):
    members = _members(tmp_path)
    edition = {**EDITION, "discs": list(EDITION["discs"])}
    if change == "missing-member":
        members = members[:1]
    elif change == "other-disc-count":
        edition["total_discs"] = 3
    else:
        members[1]["album_key"] = "someone else::other album"
    with pytest.raises(AlbumCombineConflict):
        plan_edition_combine(members, keep_index=0, edition=edition)


def test_a_taken_name_moves_nothing(tmp_path):
    members = _members(tmp_path)
    (Path(members[0]["folder_path"]) / "2-01 - South Reef.flac").write_bytes(b"y")
    with pytest.raises(AlbumCombineConflict, match="already in the folder"):
        plan_edition_combine(members, keep_index=0, edition=EDITION)


HALVES = {"edition_ref": "mb:release-2", "title": "Low Tide", "total_discs": 1,
          "discs": [{"album_key": "harbor field::low tide (part 1)", "disc_number": 1},
                    {"album_key": "harbor field::low tide (part 2)", "disc_number": 1}]}


def _halves(tmp_path):
    return [_folder(tmp_path, "harbor field::low tide (part 1)", "2012 - Low Tide (Part 1)", ["Ebb", "Shoal"]),
            _folder(tmp_path, "harbor field::low tide (part 2)", "2012 - Low Tide (Part 2)", ["Flood", "Slack"])]


def _positions(members, *numbers):
    tracks = [track for member in members for track in member["tracks"]]
    return {track["path"]: number for track, number in zip(tracks, numbers)}


def test_two_halves_of_one_disc_become_that_disc_numbered_by_their_paired_places(tmp_path):
    members = _halves(tmp_path)
    plan = plan_edition_combine(members, keep_index=0, edition=HALVES, positions=_positions(members, 1, 2, 3, 4))
    assert [Path(target).name for _source, target in plan.moves] == ["03 - Flood.flac", "04 - Slack.flac"]
    writes = {Path(path).name: values for path, values in plan.tag_writes.items()}
    assert writes["01 - Ebb.flac"] == {"album": "Low Tide", "disc_number": 1, "total_discs": 1}
    assert writes["03 - Flood.flac"] == {"album": "Low Tide", "disc_number": 1, "total_discs": 1, "track_number": 3}
    assert plan.discs == [{"disc_number": 1, "track_numbers": [1, 2, 3, 4]}]


@pytest.mark.parametrize("case", ["collision", "unpaired"])
def test_halves_refuse_a_shared_or_missing_paired_place(tmp_path, case):
    members = _halves(tmp_path)
    positions = _positions(members, 1, 2, 2, 4) if case == "collision" else _positions(members, 1, 2, 3)
    message = "same place" if case == "collision" else "no paired place"
    with pytest.raises(AlbumCombineConflict, match=message):
        plan_edition_combine(members, keep_index=0, edition=HALVES, positions=positions)


def test_the_plan_lists_each_discs_resulting_track_numbers(tmp_path):
    plan = plan_edition_combine(_members(tmp_path), keep_index=0, edition=EDITION)
    assert plan.discs == [{"disc_number": 1, "track_numbers": [1, 2]}, {"disc_number": 2, "track_numbers": [1, 2]}]


class _References:
    def matches(self, token, *, library_id, album_key, paths):
        return token == f"{album_key}:" + "|".join(sorted(str(path) for path in paths))


def _ref(member):
    return f"{member['album_key']}:" + "|".join(sorted(str(track["path"]) for track in member["tracks"]))


class _Reservation:
    released = False

    def release(self):
        self.released = True


def _edition_service(members, calls, edition=EDITION, positions=None):
    import shutil

    from music_app.services.album_folder_combine import AlbumFolderCombineService

    reservation = _Reservation()
    calls["reservation"] = reservation

    def relocate(*, library_id, album_key, moves, reserved):
        calls.setdefault("relocated", []).append((album_key, [dict(move) for move in moves], reserved))
        for move in moves:
            shutil.move(str(move["source"]), str(move["target"]))

    return AlbumFolderCombineService(
        {}, load_detail=lambda key: pytest.fail("an edition never reads the one album's detail"),
        references=_References(),
        publish=lambda **values: calls.setdefault("published", []).append(values) or {},
        refresh_entries=lambda moves: {target: {"path": target} for target in moves.values()},
        root_for_path=lambda path: "main", relocate=relocate,
        track_ids=lambda paths: {path: 1 for path in paths},
        read_edition=lambda library_id, album_key: calls.setdefault("read", []).append(album_key) or (
            edition, members, positions or {}),
        reservation_acquirer=lambda keys: calls.setdefault("reserved", []).append(sorted(keys)) or reservation,
        append_history=lambda entry: calls.setdefault("history", []).append(entry))


def test_the_preview_lists_the_plan_and_moves_nothing(tmp_path):
    members = _members(tmp_path)
    before = sorted(str(path) for path in tmp_path.rglob("*"))
    calls = {}
    preview = _edition_service(members, calls).combine_edition(
        library_id=1, album_key=members[1]["album_key"], keep_ref=_ref(members[0]), preview=True)
    assert preview == {"title": "Tidal Atlas", "total_discs": 2, "moved": 2,
                       "kept_folder": members[0]["folder_path"],
                       "discs": [{"disc_number": 1, "track_numbers": [1, 2]},
                                 {"disc_number": 2, "track_numbers": [1, 2]}]}
    assert sorted(str(path) for path in tmp_path.rglob("*")) == before
    assert "reserved" not in calls and "relocated" not in calls


def test_combining_moves_under_the_reservation_and_returns_each_albums_tag_updates(tmp_path):
    members = _members(tmp_path)
    kept = Path(members[0]["folder_path"])
    calls = {}
    result = _edition_service(members, calls).combine_edition(
        library_id=1, album_key=members[0]["album_key"], keep_ref=_ref(members[0]))

    assert calls["read"] == [members[0]["album_key"]] * 2, "read again under the reservation"
    [(album_key, moves, reserved)] = calls["relocated"]
    assert reserved is True and [Path(move["target"]).name for move in moves] == [
        "2-01 - South Reef.flac", "2-02 - Undertow.flac"]
    assert not Path(members[1]["folder_path"]).exists(), "the emptied folder is removed"
    assert calls["reservation"].released and len(calls["published"]) == 1
    assert result["moved"] == 2
    assert [(update["album_key"], sorted(Path(path).name for path in update["updates"]))
            for update in result["tag_updates"]] == [
        (members[0]["album_key"], ["01 - North Shore.flac", "02 - Salt Wind.flac"]),
        (members[1]["album_key"], ["2-01 - South Reef.flac", "2-02 - Undertow.flac"])]
    assert result["tag_updates"][1]["updates"][str(kept / "2-01 - South Reef.flac")] == {
        "album": "Tidal Atlas", "disc_number": "2", "total_discs": "2"}


def test_an_album_no_longer_in_an_edition_or_a_stale_choice_moves_nothing(tmp_path):
    from music_app.services.album_folder_combine import AlbumFolderCombineService  # noqa: F401

    members = _members(tmp_path)
    calls = {}
    service = _edition_service(members, calls)
    service._read_edition = lambda library_id, album_key: None
    with pytest.raises(AlbumCombineConflict, match="no longer"):
        service.combine_edition(library_id=1, album_key=members[0]["album_key"], keep_ref=_ref(members[0]))
    with pytest.raises(AlbumCombineConflict):
        _edition_service(members, calls).combine_edition(
            library_id=1, album_key=members[0]["album_key"], keep_ref="stale")
    assert "relocated" not in calls


def test_combining_again_after_the_moves_plans_no_moves_and_returns_only_the_tags(tmp_path):
    members = _members(tmp_path)
    kept = Path(members[0]["folder_path"])
    _edition_service(members, {}).combine_edition(
        library_id=1, album_key=members[0]["album_key"], keep_ref=_ref(members[0]))
    # The moves landed but no tag was saved: the listing now finds both albums' files in the kept folder.
    moved = [{**member, "folder_path": str(kept), "tracks": [
        {**track, "path": str(kept / name)} for track, name in zip(member["tracks"], (
            "2-01 - South Reef.flac", "2-02 - Undertow.flac"))]} if index else member
        for index, member in enumerate(members)]
    calls = {}
    result = _edition_service(moved, calls).combine_edition(
        library_id=1, album_key=members[0]["album_key"], keep_ref=_ref(moved[0]))
    assert "relocated" not in calls and "published" not in calls, "nothing is left to move"
    assert result["moved"] == 0
    assert result["tag_updates"][1]["updates"] == {
        str(kept / "2-01 - South Reef.flac"): {"album": "Tidal Atlas", "disc_number": "2", "total_discs": "2"},
        str(kept / "2-02 - Undertow.flac"): {"album": "Tidal Atlas", "disc_number": "2", "total_discs": "2"}}


def test_a_file_gone_from_disk_since_the_listing_moves_nothing(tmp_path):
    members = _members(tmp_path)
    Path(members[1]["tracks"][0]["path"]).unlink()
    before = sorted(str(path) for path in tmp_path.rglob("*"))
    calls = {}
    with pytest.raises(AlbumCombineConflict, match=r'"01 - South Reef\.flac" changed on disk.*Nothing was moved'):
        _edition_service(members, calls).combine_edition(
            library_id=1, album_key=members[0]["album_key"], keep_ref=_ref(members[0]))
    assert sorted(str(path) for path in tmp_path.rglob("*")) == before
    assert "relocated" not in calls and "reserved" not in calls, "refused before anything is reserved"


def _decision(album_key, quality, *, pairing=(), unpaired=(), medium=(1, 2, 3, 4)):
    return {"album_key": album_key, "match_quality": quality, "track_pairing": list(pairing),
            "unpaired_release_positions": list(unpaired), "disc": 1, "medium_positions": list(medium)}


def test_paired_places_come_from_the_stored_pairing_or_the_medium_less_its_unpaired_places(tmp_path):
    from music_app.services.album_folder_combine import paired_positions

    members = _halves(tmp_path)
    first, second = (member["album_key"] for member in members)
    places = paired_positions([
        # The first half kept its order: the medium's places less the two it lacks, in order.
        _decision(first, "order_exact", unpaired=[{"release_disc": 1, "release_position": 2},
                                                  {"release_disc": 1, "release_position": 4}]),
        # The second half was reordered: its stored pairing names each file's place.
        _decision(second, "reordered", pairing=[
            {"disc_number": 1, "track_number": 1, "release_disc": 1, "release_position": 4},
            {"disc_number": 1, "track_number": 2, "release_disc": 1, "release_position": 2}]),
    ], members)
    paths = [track["path"] for member in members for track in member["tracks"]]
    assert [places.get(path) for path in paths] == [1, 3, 4, 2]


@pytest.mark.parametrize("decision", [
    {"match_quality": "ambiguous"},
    {"match_quality": "order_exact", "unpaired_release_positions": [
        {"release_disc": 1, "release_position": 2, "disc_number": 1, "track_number": 2}]},
    {"match_quality": "order_exact", "medium_positions": [1, 2, 3]},
])
def test_an_untrusted_or_unconfirmed_or_uneven_match_gives_no_places(tmp_path, decision):
    from music_app.services.album_folder_combine import paired_positions

    members = _halves(tmp_path)
    assert paired_positions([{**_decision(members[0]["album_key"], "order_exact"), **decision}], members[:1]) == {}


def test_the_moves_reach_log_history_under_the_editions_title(tmp_path):
    members = _members(tmp_path)
    calls = {}
    _edition_service(members, calls).combine_edition(
        library_id=1, album_key=members[0]["album_key"], keep_ref=_ref(members[0]))
    [entry] = calls["history"]
    assert (entry["action"], entry["event_type"], entry["album"]) == ("Combine moved files", "album_combine_move",
                                                                      "Tidal Atlas")
    assert entry["message"] == ('Moved into "2011 - Tidal Atlas (CD 1)": 01 - South Reef.flac → 2-01 - South Reef.flac;'
                                " 02 - Undertow.flac → 2-02 - Undertow.flac")
    assert str(tmp_path) not in repr(entry)


def test_each_albums_tag_entry_lists_every_changed_tag_old_to_new_by_file_name(tmp_path):
    from music_app.services.album_folder_combine import combine_tags_history_entry

    members = _members(tmp_path)
    members[1]["tracks"][0]["total_discs"] = "1"
    result = _edition_service(members, {}).combine_edition(
        library_id=1, album_key=members[0]["album_key"], keep_ref=_ref(members[0]))
    entry = combine_tags_history_entry(result["tag_updates"][1])
    assert (entry["action"], entry["event_type"], entry["album"]) == ("Combine wrote tags", "album_combine_tags",
                                                                      "Tidal Atlas (CD 2)")
    assert entry["file_names"] == ["2-01 - South Reef.flac", "2-02 - Undertow.flac"]
    assert entry["message"] == (
        '2-01 - South Reef.flac: Album "Tidal Atlas (CD 2)" → "Tidal Atlas", Disc "1" → "2", Discs "1" → "2"; '
        '2-02 - Undertow.flac: Album "Tidal Atlas (CD 2)" → "Tidal Atlas", Disc "1" → "2", Discs (blank) → "2"')
    assert str(tmp_path) not in repr(entry)
