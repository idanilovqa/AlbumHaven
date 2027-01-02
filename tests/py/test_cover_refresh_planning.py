from __future__ import annotations
from tests.py.cover_unit_safety import cover_unit_transports

from pathlib import Path

import pytest
from PIL import Image

from music_app.services import cover_refresh_planning
from music_app.services import cover_refresh_policy


@pytest.mark.parametrize("origin,provenance,edge", [
    ("automatic", None, 2000), ("user", None, 2000), ("user", "explicit", 1200),
])
def test_cover_jobs_skip_adequate_selected_remote_artwork(tmp_path, monkeypatch, origin, provenance, edge):
    monkeypatch.setattr(cover_refresh_policy, "AUTOMATIC_COVER_REPAIR_MIN_EDGE", 2000)
    jobs = cover_refresh_planning.build_cover_refresh_jobs({str(tmp_path / "Album" / "song.mp3"): {
        "album_artist": "Artist", "album": "Album", "album_id": 12,
        "selected_cover_origin": origin, "selected_cover_provenance": provenance,
        "selected_remote_cover_url": "https://images.example/adequate.png",
        "selected_remote_cover_width": edge, "selected_remote_cover_height": edge,
    }}, require_missing_cover=True)
    assert jobs == []


def test_album_selection_dominates_stale_missing_cover_on_sibling_track(tmp_path, monkeypatch):
    monkeypatch.setattr(cover_refresh_policy, "AUTOMATIC_COVER_REPAIR_MIN_EDGE", 2000)
    album_folder = tmp_path / "Album"
    selected = {
        "album_artist": "Artist",
        "album": "Album",
        "album_id": 12,
        "selected_cover_origin": "user",
        "selected_cover_provenance": "explicit",
        "selected_remote_cover_url": "https://images.example/adequate.png",
        "selected_remote_cover_width": 1200,
        "selected_remote_cover_height": 1200,
    }
    stale = {"album_artist": "Artist", "album": "Album", "album_id": 12}

    jobs = cover_refresh_planning.build_cover_refresh_jobs(
        {
            str(album_folder / "01.mp3"): stale,
            str(album_folder / "02.mp3"): selected,
        },
        require_missing_cover=True,
    )

    assert jobs == []


@pytest.mark.parametrize("selected_first", [True, False])
def test_conflicting_album_ids_do_not_share_selected_remote_artwork(
    tmp_path,
    selected_first,
):
    album_folder = tmp_path / "Album"
    selected = {
        "album_artist": "Artist",
        "album": "Album",
        "album_id": 12,
        "selected_cover_origin": "user",
        "selected_cover_provenance": "explicit",
        "selected_remote_cover_url": "https://images.example/adequate.png",
        "selected_remote_cover_width": 1200,
        "selected_remote_cover_height": 1200,
    }
    conflicting = {
        "album_artist": "Artist",
        "album": "Album",
        "album_id": 13,
    }
    ordered = [selected, conflicting] if selected_first else [conflicting, selected]

    jobs = cover_refresh_planning.build_cover_refresh_jobs(
        {
            str(album_folder / f"0{index}.mp3"): entry
            for index, entry in enumerate(ordered, start=1)
        },
        require_missing_cover=True,
    )

    assert jobs == [], "a folder holding two albums is not queued, so neither album borrows the other's cover"


@pytest.mark.parametrize("selected_first", [True, False])
def test_missing_album_id_does_not_conflict_with_identified_sibling_selection(
    tmp_path,
    selected_first,
):
    album_folder = tmp_path / "Album"
    selected = {
        "album_artist": "Artist",
        "album": "Album",
        "album_id": 12,
        "selected_cover_origin": "user",
        "selected_cover_provenance": "explicit",
        "selected_remote_cover_url": "https://images.example/adequate.png",
        "selected_remote_cover_width": 1200,
        "selected_remote_cover_height": 1200,
    }
    unidentified = {"album_artist": "Artist", "album": "Album", "album_id": None}
    ordered = [selected, unidentified] if selected_first else [unidentified, selected]

    jobs = cover_refresh_planning.build_cover_refresh_jobs(
        {
            str(album_folder / f"0{index}.mp3"): entry
            for index, entry in enumerate(ordered, start=1)
        },
        require_missing_cover=True,
    )

    assert jobs == []


@pytest.mark.parametrize("unidentified_first", [True, False])
def test_unidentified_sibling_cannot_donate_selected_remote_artwork(
    tmp_path,
    unidentified_first,
):
    album_folder = tmp_path / "Album"
    identified = {"album_artist": "Artist", "album": "Album", "album_id": 12}
    unidentified = {
        "album_artist": "Artist",
        "album": "Album",
        "album_id": None,
        "selected_cover_origin": "user",
        "selected_cover_provenance": "explicit",
        "selected_remote_cover_url": "https://images.example/unowned.png",
        "selected_remote_cover_width": 1200,
        "selected_remote_cover_height": 1200,
    }
    ordered = [unidentified, identified] if unidentified_first else [identified, unidentified]

    jobs = cover_refresh_planning.build_cover_refresh_jobs(
        {
            str(album_folder / f"0{index}.mp3"): entry
            for index, entry in enumerate(ordered, start=1)
        },
        require_missing_cover=True,
    )

    assert len(jobs) == 1
    assert jobs[0]["needs_cover_fetch"] is True
    assert not jobs[0].get("selected_remote_cover_url")


@pytest.mark.parametrize("require_missing_cover", [False, True])
@pytest.mark.parametrize("persisted_markers", [False, True])
def test_cover_jobs_exclude_mixed_and_orphan_sources_but_keep_disc_siblings(
    tmp_path, require_missing_cover, persisted_markers,
):
    entries = {}
    for disc in (1, 2):
        for number in (1, 2):
            path = str(tmp_path / "Real Album" / f"CD{disc}" / f"{number}.mp3")
            entries[path] = {
                "album_artist": "Artist", "artist": "Artist", "album": "Album",
                "title": f"Disc {disc} Song {number}", "duration_seconds": 120,
                "album_id": 12, "cover_path": None,
            }
    excluded = [str(tmp_path / "Mixed" / "copied.mp3"),
                str(tmp_path / "Mixed" / "unrelated.mp3"),
                str(tmp_path / "Orphan" / "copied.mp3")]
    for path in excluded:
        unrelated = path.endswith("unrelated.mp3")
        entries[path] = {
            "album_artist": "Artist", "artist": "Artist",
            "album": "Unrelated" if unrelated else "Album",
            "title": "Unrelated" if unrelated else "Disc 1 Song 1",
            "duration_seconds": 120, "album_id": 12, "cover_path": None,
        }
        if persisted_markers:
            entries[path]["local_album_membership_problem"] = "Rejected physical source"
    jobs = cover_refresh_planning.build_cover_refresh_jobs(
        entries, require_missing_cover=require_missing_cover,
    )
    expected_excluded = set(excluded if persisted_markers else (excluded[0], excluded[2]))
    assert {track for job in jobs for track in job["track_paths"]} == set(entries) - expected_excluded
    if not persisted_markers:
        unrelated_jobs = [job for job in jobs if excluded[1] in job["track_paths"]]
        assert len(unrelated_jobs) == 1
        assert unrelated_jobs[0]["track_paths"] == [excluded[1]]
        assert unrelated_jobs[0]["album"] == "Unrelated"
    assert all(job["needs_cover_fetch"] for job in jobs)


@pytest.mark.parametrize("require_missing_cover", [False, True])
def test_cover_jobs_skip_persisted_rejection_without_other_source_inventory(tmp_path, require_missing_cover):
    path = str(tmp_path / "Orphan" / "song.mp3")
    assert cover_refresh_planning.build_cover_refresh_jobs({path: {
        "album_artist": "Artist", "album": "Album", "album_id": 12,
        "cover_path": None, "local_album_membership_problem": "Orphan album copy",
    }}, require_missing_cover=require_missing_cover) == []


class _LoggerStub:
    def __init__(self) -> None:
        self.verbose_calls: list[tuple[str, tuple[object, ...]]] = []

    def verbose(self, message: str, *args: object) -> None:
        self.verbose_calls.append((message, args))


def test_cover_jobs_carry_selected_cover_without_replacing_physical_path(tmp_path, monkeypatch):
    selected = tmp_path / "Artwork" / "selected.jpg"
    physical = tmp_path / "Album" / "folder.jpg"
    entry = {"album_artist": "Artist", "album": "Album", "album_id": 12,
             "cover_selection_origin": "automatic", "selected_cover_origin": "user", "cover_path": str(physical),
             "selected_cover_path": str(selected)}
    monkeypatch.setattr(cover_refresh_planning, "_local_cover_edge", lambda *_args: 100)
    jobs = cover_refresh_planning.build_cover_refresh_jobs({str(tmp_path / "Album" / "01.mp3"): entry})
    assert jobs[0]["selected_cover_path"] == str(selected)
    assert jobs[0]["cover_selection_origin"] == "user"
    assert jobs[0]["needs_cover_fetch"] is True
    assert entry["cover_selection_origin"] == "automatic"
    assert entry["cover_path"] == str(physical)


@pytest.mark.parametrize("dimensions,expected_count", [((1200, 1200), 0), ((1600, 1199), 1), ((1199, 1600), 1)])
def test_planner_checks_the_explicit_selected_artwork_before_automatic_fetch(tmp_path, dimensions, expected_count):
    selected = tmp_path / "selected.png"
    Image.new("RGB", dimensions, "green").save(selected)
    folder = tmp_path / "Album"
    folder.mkdir()
    physical = folder / "cover.png"
    Image.new("RGB", (200, 200), "blue").save(physical)
    jobs = cover_refresh_planning.build_cover_refresh_jobs({str(folder / "song.mp3"): {
        "album_artist": "Artist", "album": "Album", "album_id": 12,
        "cover_selection_origin": "user", "selected_cover_origin": "user",
        "selected_cover_path": str(selected), "cover_path": str(physical),
    }})
    assert len(jobs) == expected_count


def test_a_folder_of_two_album_ids_is_left_out_of_the_cover_search(tmp_path, monkeypatch):
    # Owner, 2026-12-02: covers are saved and read per folder, so a folder holding two albums has no cover
    # the search could give either of them; even a cover that needs an upgrade is not looked up.
    selected = str(tmp_path / "selected.jpg")
    entries = {str(tmp_path / "Album" / f"{index}.mp3"): {
        "album_artist": "Artist", "album": "Album", "album_id": index,
        "cover_selection_origin": "user", "selected_cover_path": selected,
    } for index in (12, 13)}
    monkeypatch.setattr(cover_refresh_planning, "_local_cover_edge", lambda *_args: 10)
    assert cover_refresh_planning.build_cover_refresh_jobs(entries) == []


def test_a_folder_of_different_albums_is_left_out_of_the_cover_search(tmp_path):
    folder = tmp_path / "Unsorted Music"
    entries = {
        str(folder / "kansas.mp3"): {
            "album_artist": "Kansas", "album": "Leftoverture", "year": 1976,
            "album_id": 12, "cover_path": None,
        },
        str(folder / "iona.mp3"): {
            "album_artist": "Iona", "album": "The River Flows", "year": 2002,
            "album_id": 13, "cover_path": None,
        },
    }

    assert cover_refresh_planning.build_cover_refresh_jobs(entries) == []


def test_a_folder_of_two_identified_albums_and_an_unidentified_file_is_left_out_of_the_cover_search(tmp_path):
    folder = tmp_path / "Album"
    entries = {
        str(folder / f"{index}.mp3"): {"album_artist": "Artist", "album": "Album", "album_id": album_id}
        for index, album_id in enumerate((12, None, 13), start=1)
    }

    assert cover_refresh_planning.build_cover_refresh_jobs(entries) == []


def test_entries_without_an_id_never_join_a_different_album(tmp_path):
    # Two files per album: a folder of lone files of unrelated albums holds loose tracks, not albums (below).
    folder = tmp_path / "Unsorted Music"
    albums = (("Harbor Lights", "Tidal Atlas", 12), ("Copper Fen", "Low Meridian", None), ("Harbor Lights", "Glass Weir", None))
    entries = {
        str(folder / f"{album} {track}.mp3"): {"album_artist": artist, "album": album, "album_id": album_id}
        for artist, album, album_id in albums for track in (1, 2)
    }

    jobs = cover_refresh_planning.build_cover_refresh_jobs(entries)

    assert {(job["album"], job["album_id"], len(job["track_paths"])) for job in jobs} == {
        ("Tidal Atlas", 12, 2), ("Low Meridian", None, 2), ("Glass Weir", None, 2),
    }


def test_lone_files_of_unrelated_albums_in_one_folder_are_loose_tracks_with_no_cover_search(tmp_path):
    folder = tmp_path / "Unsorted Music"
    entries = {
        str(folder / f"{index}.mp3"): {"album_artist": artist, "album": album, "album_id": None}
        for index, (artist, album) in enumerate(
            (("Harbor Lights", "Tidal Atlas"), ("Copper Fen", "Low Meridian"), ("Harbor Lights", "Glass Weir")), start=1)
    }

    assert cover_refresh_planning.build_cover_refresh_jobs(entries) == []


def test_build_cover_refresh_jobs_groups_folder_tracks_and_logs_summary(tmp_path: Path):
    logger = _LoggerStub()
    album_folder = tmp_path / "Artist" / "Album"
    album_folder.mkdir(parents=True)
    first_track = (album_folder / "01 Song.mp3").resolve()
    second_track = (album_folder / "02 Song.mp3").resolve()
    first_track.write_bytes(b"a")
    second_track.write_bytes(b"b")

    jobs = cover_refresh_planning.build_cover_refresh_jobs(
        {
            str(first_track): {
                "album_artist": "Artist",
                "album": "Album",
                "edition": "Deluxe",
                "year": 2001,
                "cover_path": None,
            },
            str(second_track): {
                "artist": "Artist",
                "album": "Album",
                "cover_path": None,
            },
        },
        logger=logger,
    )

    assert len(jobs) == 1
    assert jobs[0]["folder"] == album_folder
    assert jobs[0]["track_paths"] == [str(first_track), str(second_track)]
    assert jobs[0]["artist"] == "Artist"
    assert jobs[0]["album"] == "Album"
    assert jobs[0]["edition"] == "Deluxe"
    assert jobs[0]["year"] == 2001
    assert jobs[0]["needs_cover_fetch"] is True
    assert logger.verbose_calls[0][0].startswith("Cover jobs built")
    assert logger.verbose_calls[0][1][:3] == (1, 1, 0)


def test_build_cover_refresh_jobs_copies_normalized_cover_selection_origin_to_every_job(
    tmp_path: Path,
):
    entries = {}
    expected_origins = {
        "User Album": "user",
        "Automatic Album": "automatic",
        "Unowned Album": None,
    }
    for index, (album, raw_origin) in enumerate(
        [
            ("User Album", " USER "),
            ("Automatic Album", "Automatic"),
            ("Unowned Album", "legacy"),
        ],
        start=1,
    ):
        track_path = (tmp_path / f"Artist {index}" / album / "song.mp3").resolve()
        track_path.parent.mkdir(parents=True)
        track_path.write_bytes(b"track")
        entries[str(track_path)] = {
            "album_artist": f"Artist {index}",
            "album": album,
            "cover_path": None,
            "cover_selection_origin": raw_origin,
        }

    jobs = cover_refresh_planning.build_cover_refresh_jobs(entries)

    assert len(jobs) == 3
    assert {
        str(job["album"]): job["cover_selection_origin"]
        for job in jobs
    } == expected_origins


def test_build_cover_refresh_jobs_skips_existing_cover_when_missing_only_requested(tmp_path: Path, monkeypatch):
    logger = _LoggerStub()
    album_folder = tmp_path / "Artist" / "Album"
    album_folder.mkdir(parents=True)
    track_path = (album_folder / "song.mp3").resolve()
    cover_path = (album_folder / "cover.jpg").resolve()
    track_path.write_bytes(b"track")
    cover_path.write_bytes(b"cover")

    # A current authoritative local cover should not be re-queued for the
    # missing-cover-only path when the upgrade check says no refresh is needed.
    monkeypatch.setattr(
        cover_refresh_planning,
        "_local_cover_edge", lambda *_args: 10_000,
    )

    jobs = cover_refresh_planning.build_cover_refresh_jobs(
        {
            str(track_path): {
                "album_artist": "Artist",
                "album": "Album",
                "cover_path": str(cover_path),
            }
        },
        require_missing_cover=True,
        logger=logger,
    )

    assert jobs == []
    assert logger.verbose_calls[0][1][:3] == (1, 0, 1)
    assert logger.verbose_calls[0][1][3] == [
        {
            "folder": str(album_folder),
            "artist": "Artist",
            "album": "Album",
            "track_count": 1,
            "reason": "cover_already_present",
        }
    ]


def test_build_cover_refresh_jobs_measures_a_shared_cover_once(tmp_path: Path, monkeypatch):
    folder = tmp_path / "Artist" / "Album"
    folder.mkdir(parents=True)
    cover = folder / "cover.jpg"
    cover.write_bytes(b"cover")
    tracks = [folder / f"0{index}.mp3" for index in (1, 2)]
    checked: list[Path] = []
    monkeypatch.setattr(
        cover_refresh_planning, "_local_cover_edge",
        lambda path, _entry, _entry_cover_path: checked.append(path) or 10_000,
    )

    jobs = cover_refresh_planning.build_cover_refresh_jobs(
        {str(track): {"album_artist": "Artist", "album": "Album", "cover_path": str(cover)} for track in tracks},
        require_missing_cover=True,
    )

    assert jobs == []
    assert checked == [cover]


def test_build_cover_refresh_jobs_keeps_missing_track_cover_semantics(tmp_path: Path, monkeypatch):
    folder = tmp_path / "Artist" / "Album"
    folder.mkdir(parents=True)
    cover = folder / "cover.jpg"
    cover.write_bytes(b"cover")
    monkeypatch.setattr(cover_refresh_planning, "_local_cover_edge", lambda *_args: 10_000)

    jobs = cover_refresh_planning.build_cover_refresh_jobs(
        {
            str(folder / "01.mp3"): {"album_artist": "Artist", "album": "Album", "cover_path": str(cover)},
            str(folder / "02.mp3"): {"album_artist": "Artist", "album": "Album", "cover_path": None},
        },
        require_missing_cover=True,
    )

    assert len(jobs) == 1
    assert jobs[0]["needs_cover_fetch"] is True


@pytest.mark.parametrize("kind,needs_fetch", [("missing", True), ("corrupt", True), ("disappearing", True), ("small", True), ("adequate", False)])
def test_planner_uses_one_owned_existence_probe_per_cover(tmp_path, monkeypatch, kind, needs_fetch):
    cover = tmp_path / "cover.jpg"
    if kind == "corrupt":
        cover.write_bytes(b"not an image")
    elif kind != "missing":
        Image.new("RGB", (1199 if kind == "small" else 1200, 1200)).save(cover)
    probes = []
    original_exists = Path.exists
    def counted_exists(path):
        if path == cover:
            probes.append(path)
            if kind == "disappearing" and len(probes) == 1:
                cover.unlink()
                return True
        return original_exists(path)
    monkeypatch.setattr(Path, "exists", counted_exists)
    jobs = cover_refresh_planning.build_cover_refresh_jobs(
        {str(tmp_path / f"{i}.mp3"): {"album_artist": "Artist", "album": "Album", "cover_path": str(cover)} for i in range(3)},
        require_missing_cover=True,
    )
    assert bool(jobs) is needs_fetch
    assert probes == [cover]


@pytest.mark.parametrize("shared_cover", [True, False])
def test_planner_measures_each_cover_path_once(tmp_path, monkeypatch, shared_cover):
    checked = []
    monkeypatch.setattr(
        cover_refresh_planning, "_local_cover_edge",
        lambda path, _entry, _entry_cover_path: checked.append(path) or 10_000,
    )
    entries = {}
    for index in range(2):
        folder = tmp_path / str(index)
        folder.mkdir()
        cover = tmp_path / ("shared.jpg" if shared_cover else f"{index}.jpg")
        cover.write_bytes(b"cover")
        entries[str(folder / "song.mp3")] = {"album_artist": "Artist", "album": f"Album {index}", "cover_path": str(cover)}
    assert cover_refresh_planning.build_cover_refresh_jobs(entries, require_missing_cover=True) == []
    assert len(checked) == (1 if shared_cover else 2)


@pytest.mark.parametrize("explicit_first", [True, False])
def test_planner_shared_cover_keeps_explicit_and_repair_thresholds_independent(tmp_path, monkeypatch, explicit_first):
    monkeypatch.setattr(cover_refresh_policy, "AUTOMATIC_COVER_REPAIR_MIN_EDGE", 2000)
    cover = tmp_path / "shared.jpg"
    Image.new("RGB", (1600, 1600)).save(cover)
    entries = {}
    order = ["explicit", "legacy"] if explicit_first else ["legacy", "explicit"]
    for provenance in order:
        folder = tmp_path / provenance
        folder.mkdir()
        entries[str(folder / "song.mp3")] = {
            "album_artist": "Artist", "album": "Album", "cover_path": str(cover),
            "cover_selection_origin": "user",
            "cover_selection_provenance": "explicit" if provenance == "explicit" else None,
        }
    jobs = cover_refresh_planning.build_cover_refresh_jobs(
        entries, require_missing_cover=True,
    )
    assert [job["folder"].name for job in jobs] == ["legacy"]
    assert jobs[0]["needs_cover_fetch"] is True


def test_cover_refresh_planning_contract_checks_each_cover_once_regardless_of_track_count(tmp_path, monkeypatch):
    from PIL import Image

    from music_app.services import covers
    from music_app.services.cover_refresh_planning import build_cover_refresh_jobs
    from tests.py.bounded_interactions import OperationCounts, measure_scale_pair
    from tests.py.filesystem_operation_counting import count_filesystem_and_media

    album_count = 20

    def run(track_count: int) -> OperationCounts:
        file_cache = {}
        for album_index in range(album_count):
            folder = tmp_path / f"tracks-{track_count}" / f"Artist {album_index}" / "Album"
            folder.mkdir(parents=True)
            cover = folder / "cover.jpg"
            Image.new("RGB", (64, 64), "red").save(cover)
            for track_index in range(track_count // album_count):
                file_cache[str(folder / f"{track_index:03d}.mp3")] = {
                    "album": "Album", "album_artist": f"Artist {album_index}", "cover_path": str(cover),
                }
        counts = OperationCounts()
        with count_filesystem_and_media(monkeypatch, counts, media_modules=(covers,)):
            jobs = build_cover_refresh_jobs(file_cache)
        assert len(jobs) == album_count and all(job["needs_cover_fetch"] for job in jobs)
        return counts

    small, production = measure_scale_pair(
        interaction_id="py:services/cover_refresh_planning.py#build_cover_refresh_jobs",
        small=album_count,
        large=1_000,
        run=run,
        budgets={"filesystem_enumerations": 0, "stat_calls": 2 * album_count, "open_calls": 0, "media_parses": album_count},
        growth=("stat_calls", 0),
    )
    assert small == production


def test_a_stale_stored_mixed_label_keeps_the_file_in_its_album_cover_job(tmp_path):
    """Older scans stored "Mixed album metadata in one folder" for any folder of two album names; the strict rule
    owns that reason now (owner, fix A, 2026-11-25), so the stored label no longer takes a file out of its album."""
    entries = {
        str(tmp_path / "Album" / f"{number}.mp3"): {
            "album_artist": "Artist", "artist": "Artist", "album": "Album", "title": f"Song {number}",
            "track_number": number, "duration_seconds": 120 + number, "album_id": 12, "cover_path": None,
        }
        for number in (1, 2)
    }
    stale = str(tmp_path / "Album" / "1.mp3")
    entries[stale]["local_album_membership_problem"] = "Mixed album metadata in one folder"

    jobs = cover_refresh_planning.build_cover_refresh_jobs(entries)

    assert sorted(track for job in jobs for track in job["track_paths"]) == sorted(entries)
def test_loose_track_folder_is_not_queued_but_the_same_album_folder_is(tmp_path):
    loose = tmp_path / "Artist" / "!Non album"
    real = tmp_path / "Artist" / "2001 - Album"
    jobs = cover_refresh_planning.build_cover_refresh_jobs({
        str(loose / "01 Song.mp3"): {"album_artist": "Artist", "album": "Album", "album_id": 12},
        str(loose / "02 Other.mp3"): {"album_artist": "Artist", "album": "Single", "album_id": 13},
        str(real / "01 Song.mp3"): {"album_artist": "Artist", "album": "Album", "album_id": 12},
    })
    assert [job["folder"] for job in jobs] == [real]
    assert jobs[0]["album_id"] == 12


def test_planning_uses_stored_cover_sizes_and_queues_worst_covers_first(tmp_path, monkeypatch):
    monkeypatch.setattr(cover_refresh_policy, "AUTOMATIC_COVER_REPAIR_MIN_EDGE", 1200)
    monkeypatch.setattr(
        cover_refresh_planning, "image_dimensions",
        lambda _path: (_ for _ in ()).throw(AssertionError("a stored size must not open the image")),
    )

    def track(folder: str, album_id: int, cover_edge: int | None):
        entry = {"album_artist": "Artist", "album": folder, "album_id": album_id}
        if cover_edge is not None:
            entry.update(
                cover_path=str(tmp_path / folder / "cover.jpg"),
                local_cover_width=cover_edge, local_cover_height=cover_edge + 10,
            )
        return str(tmp_path / folder / "01.mp3"), entry

    jobs = cover_refresh_planning.build_cover_refresh_jobs(dict([
        track("Good", 1, 1500),
        track("Under goal", 2, 900),
        track("Tiny", 3, 200),
        track("No cover", 4, None),
        track("Small", 5, 600),
    ]))

    assert [(job["folder"].name, job["needs_cover_fetch"]) for job in jobs] == [
        ("No cover", True), ("Tiny", True), ("Small", True), ("Under goal", True), ("Good", False),
    ]


def test_albums_named_from_their_folders_are_searched_by_that_name(tmp_path):
    """A box folder of four works, each in its disc folders, whose files name an artist and no album: the library
    names each album from its folders, and the cover search asks for it by that name."""
    box = tmp_path / "Ilse Varnholt" / "The Salt Road Cycle"
    works = {"The Ferry at Dusk": (41, 2), "The Lantern Keeper": (42, 4), "Ashes of the Mill": (43, 4),
             "The Last Causeway": (44, 4)}
    entries = {
        str(box / work / f"CD{disc}" / f"{number:02d}.mp3"): {
            "artist": "Ilse Varnholt", "album_artist": "Ilse Varnholt", "album": "", "album_id": album_id,
            "album_from_names": {"album": work, "album_artist": "Ilse Varnholt", "artist": "Ilse Varnholt"},
        }
        for work, (album_id, discs) in works.items() for disc in range(1, discs + 1) for number in (1, 2, 3)
    }

    jobs = cover_refresh_planning.build_cover_refresh_jobs(entries)

    assert sorted((job["album"], job["folder"].name, job["album_id"], job["artist"], job["needs_cover_fetch"],
                   len(job["track_paths"])) for job in jobs) == sorted(
        (work, f"CD{disc}", album_id, "Ilse Varnholt", True, 3)
        for work, (album_id, discs) in works.items() for disc in range(1, discs + 1))
    assert all(entry["album"] == "" for entry in entries.values()), "the files' own tags are left as they were read"
