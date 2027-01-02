"""Album identity and overlapping tracks define multi-root duplicates across encodes."""

from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import pytest

from music_app.models.library import Album, Track
from music_app.services.album_local_membership import (
    local_album_membership_ctes_sql,
    physical_album_root,
    rejected_local_album_paths,
)
from music_app.services.library import (
    _link_duplicate_album_sources,
    build_albums_from_file_cache,
    get_album_duplicate_sources,
)


def _track(folder, number=1, **changes):
    values = {
        "path": Path(folder) / f"{number:02d}.flac",
        "title": f"Track {number}",
        "track_number": number,
        "disc_number": 1,
        "artist": "Artist One",
        "album_artist": "Artist One",
        "album": "Album One",
        "year": 2001,
        "duration_seconds": 180,
    }
    values.update(changes)
    return Track(**values)


def _sources(*tracks):
    return get_album_duplicate_sources(
        Album(key="artist one::album one", name="Album One", album_artist="Artist One", tracks=list(tracks))
    )


@pytest.mark.parametrize("change,expected_count", [
    ({"duration_seconds": 240}, 2),
    ({"title": "A different tagged title"}, 0),
    ({"edition": "Deluxe"}, 2),
    ({"artist": "Guest Performer"}, 2),
    ({"path": Path("hoard/copy/01.mp3")}, 2),
], ids=["change0", "change1", "change2", "change3", "change4"])
def test_duplicate_identity_ignores_track_and_encoding_differences(change, expected_count):
    sources = _sources(_track("main/original"), _track("hoard/copy", **change))

    assert len(sources) == expected_count
    assert {source["track_count"] for source in sources} == ({1} if expected_count else set())


def test_bonus_tracks_do_not_hide_duplicates_or_concatenate_source_queues():
    sources = _sources(
        _track("main/original"),
        _track("hoard/copy"),
        _track("hoard/copy", 2, title="Bonus track"),
        _track("arrivals/new-copy", duration_seconds=200),
    )

    assert len(sources) == 3
    assert sorted(source["track_count"] for source in sources) == [1, 1, 2]
    for source in sources:
        assert all(Path(track["path"]).parent == Path(source["folder_path"]) for track in source["tracks"])
        assert len(source["tracks"]) == source["track_count"]


@pytest.mark.parametrize("change", [
    {"year": 2002},
    {"album_artist": "Another Artist"},
    {"album": "Album-One"},
    {"album": "Album One Live"},
])
def test_different_precise_album_identity_is_not_duplicate(change):
    assert _sources(_track("main/original"), _track("hoard/copy", **change)) == []


@pytest.mark.parametrize("change", [
    {"year": None}, {"year": 0}, {"year": 99999},
    {"album_artist": ""}, {"album": ""},
])
def test_matching_unknown_or_invalid_identity_is_not_evidence_of_duplication(change):
    assert _sources(_track("main/original", **change), _track("hoard/copy", **change)) == []


@pytest.mark.parametrize("change", [{"year": 2002}, {"album_artist": "Another Artist"}, {"album": "Another Album"}])
def test_conflicting_metadata_within_both_containers_does_not_establish_identity(change):
    assert _sources(
        _track("main/original"), _track("main/original", 2, **change),
        _track("hoard/copy"), _track("hoard/copy", 2, **change),
    ) == []


def test_identity_normalizes_unicode_case_and_whitespace():
    sources = _sources(
        _track("main/original", album_artist="Beyonc\u00e9", album="The Album"),
        _track("hoard/copy", album_artist=" BEYONCE\u0301 ", album=" the   album "),
    )

    assert len(sources) == 2


def test_multidisc_album_is_one_physical_source():
    assert _sources(
        _track("main/original/CD1", disc_number=1),
        _track("main/original/CD2", disc_number=2),
    ) == []


def test_numeric_disc_folders_matching_disc_tags_are_one_physical_source():
    assert _sources(
        _track("main/original/1", disc_number=1, title="Disc One Track"),
        _track("main/original/2", disc_number=2, title="Disc Two Track"),
        _track("main/original/3", disc_number=3, title="Disc Three Track"),
        _track("main/original/4", disc_number=4, title="Disc Four Track"),
    ) == []


_DISC_PART_FOLDER_NAMES = ["Часть {}", "Part {}", "Teil {}", "CD {}", "Disc {}", "Диск {}", "{}"]


def _part_folder_album(root, folder_name, track_counts=(9, 11, 9, 8)):
    return [
        _track(f"{root}/{folder_name.format(disc_number)}", number, disc_number=disc_number, title=f"Disc {disc_number} track {number}")
        for disc_number, count in enumerate(track_counts, start=1)
        for number in range(1, count + 1)
    ]


@pytest.mark.parametrize("folder_name", _DISC_PART_FOLDER_NAMES)
def test_disc_part_folders_of_one_album_are_never_duplicate_copies(folder_name):
    tracks = _part_folder_album("main/2009 - Album One", folder_name)
    album = Album(key="artist one::album one", name="Album One", album_artist="Artist One", tracks=tracks)

    contexts = _link_duplicate_album_sources([album], defer_source_payloads=True)

    assert contexts[0]["has_duplicate_files"] is False
    assert contexts[0]["materialize_sources"]() == []
    assert _sources(*tracks) == []


def test_containers_holding_different_discs_are_not_copies_even_in_unrecognized_folders():
    assert _sources(
        _track("main/release/first half", 1, disc_number=1),
        _track("main/release/first half", 2, disc_number=1),
        _track("hoard/release/second half", 1, disc_number=2),
        _track("hoard/release/second half", 2, disc_number=2),
    ) == []


@pytest.mark.parametrize("folder_name", ["Часть {}", "Part {}", "Teil {}"])
def test_real_copy_of_a_disc_part_album_is_still_one_duplicate_pair(folder_name):
    original = _part_folder_album("main/2009 - Album One", folder_name, track_counts=(2, 3))
    flat_copy = [
        _track(
            "hoard/Album One copy",
            track.track_number,
            disc_number=track.disc_number,
            title=track.title,
            path=Path("hoard/Album One copy") / f"{index:02d}.flac",
        )
        for index, track in enumerate(original, start=1)
    ]

    sources = _sources(*original, *flat_copy)

    assert {source["folder_path"] for source in sources} == {
        str(Path("main/2009 - Album One")),
        str(Path("hoard/Album One copy")),
    }
    assert sorted(source["track_count"] for source in sources) == [5, 5]


def test_disc_part_words_do_not_merge_folders_whose_disc_tags_disagree():
    sources = _sources(
        _track("main/release/Part 1", 1, disc_number=1),
        _track("main/release/Part 2", 1, disc_number=1),
    )

    assert {source["folder_path"] for source in sources} == {
        str(Path("main/release/Part 1")),
        str(Path("main/release/Part 2")),
    }


def test_postgres_projection_keeps_disc_part_folders_out_of_duplicates():
    from music_app.services.library_browse_postgres import _duplicate_sources_from_rows

    rows = [
        {
            "album_key": "album",
            "file_private_path": str(track.path),
            "file_entry": asdict(track),
            "duration_seconds": track.duration_seconds,
        }
        for track in _part_folder_album("main/2009 - Album One", "Часть {}")
    ]

    projection = _duplicate_sources_from_rows(rows)["album"]

    assert projection["has_duplicate_files"] is False
    assert projection["duplicate_sources"] == []


def test_single_numeric_album_folders_do_not_collapse_from_matching_disc_tags():
    sources = _sources(
        _track("main/1", disc_number=1),
        _track("hoard/1", disc_number=1),
    )

    assert len(sources) == 2
    assert {source["folder_path"] for source in sources} == {
        str(Path("main/1")),
        str(Path("hoard/1")),
    }


def test_numeric_disc_folders_do_not_collapse_with_mixed_disc_tags():
    sources = _sources(
        _track("main/original/1", 1, disc_number=1),
        _track("main/original/1", 2, disc_number=2),
        _track("main/original/2", 2, disc_number=2),
    )

    assert {source["folder_path"] for source in sources} == {
        str(Path("main/original/1")),
        str(Path("main/original/2")),
    }


def test_numeric_disc_folders_build_one_album_with_all_discs():
    tracks = [
        _track(f"main/original/{disc_number}", disc_number=disc_number)
        for disc_number in range(1, 5)
    ]

    albums = build_albums_from_file_cache(
        {str(track.path): asdict(track) for track in tracks}
    )

    assert len(albums) == 1
    assert [track.disc_number for track in albums[0].tracks] == [1, 2, 3, 4]


def test_postgres_projection_keeps_numeric_disc_folders_out_of_duplicates():
    from music_app.services.library_browse_postgres import _duplicate_sources_from_rows

    tracks = [
        _track(f"main/original/{disc_number}", disc_number=disc_number)
        for disc_number in range(1, 5)
    ]
    rows = [
        {
            "album_key": "album",
            "file_private_path": str(track.path),
            "file_entry": asdict(track),
            "duration_seconds": track.duration_seconds,
        }
        for track in tracks
    ]

    projection = _duplicate_sources_from_rows(rows)["album"]

    assert projection["has_duplicate_files"] is False
    assert projection["duplicate_sources"] == []


def test_separate_tagged_releases_in_sibling_disc_folders_are_not_mixed_metadata():
    entries = [
        {**asdict(_track("main/release/CD1", album="Main Album")), "library_root_id": 1},
        {
            **asdict(_track("main/release/CD2", album="Bonus Album")),
            "library_root_id": 1,
        },
    ]

    assert rejected_local_album_paths(entries) == {}


@pytest.mark.parametrize("copy_title,expected_sources", [("Track 1", 3), ("Extra", 2)])
def test_separated_year_projection_includes_only_overlapping_track_sources(copy_title, expected_sources):
    from music_app.services.library_browse_postgres import (
        _duplicate_sources_from_rows, _duplicate_sources_for_projected_album,
    )

    rows = [
        {
            "album_key": key, "file_private_path": str(track.path),
            "file_entry": asdict(track), "duration_seconds": track.duration_seconds,
        }
        for key, track in [
            ("main", _track("main/original", edition="main")),
            ("main", _track("main/copy-a", title=copy_title, year=2002)),
            ("main", _track("main/copy-b", title=copy_title, year=2002)),
            ("reissue", _track("arrivals/reissue", year=2002, edition="reissue")),
        ]
    ]
    result = _duplicate_sources_from_rows(rows)["main"]
    sources = _duplicate_sources_for_projected_album(
        {"key": "main::year::2002", "_persisted_album_key": "main", "year": 2002}, result,
    )
    assert len(sources) == expected_sources
    assert all(track["year"] == 2002 for source in sources for track in source["tracks"])


@pytest.mark.parametrize("copy_title", ["Track 1", "Extra"])
def test_catalogue_year_projection_links_matching_track_copies_symmetrically(copy_title):
    from music_app.services.library_browse_postgres import _duplicate_sources_from_rows

    copy = _track("arrivals/reissue-2001", title=copy_title)
    tracks = [
        ("main", _track("main/original", edition="main")),
        ("deluxe", _track("hoard/deluxe", edition="deluxe")),
        ("deluxe", _track("hoard/deluxe", 2, edition="deluxe")),
        ("reissue", _track("arrivals/reissue", year=2002, edition="reissue")),
        ("reissue", copy),
    ]
    results = _duplicate_sources_from_rows([
        {
            "album_key": key, "file_private_path": str(track.path),
            "file_entry": asdict(track), "duration_seconds": track.duration_seconds,
        }
        for key, track in tracks
    ])
    for key in ("main", "reissue"):
        found = {
            track["path"] for source in results[key]["duplicate_sources"] for track in source["tracks"]
        }
        if copy_title == "Track 1":
            assert {str(track.path) for _, track in tracks if track.year == 2001} <= found
        else:
            assert str(copy.path) not in found


def test_multidisc_folders_remain_one_source_when_compared_with_flat_copy():
    entries = [
        {**asdict(_track("main/release/CD1", 1)), "library_root_id": 1},
        {**asdict(_track("main/release/CD2", 2)), "library_root_id": 1},
        {**asdict(_track("hoard/flat-copy", 1)), "library_root_id": 2},
        {**asdict(_track("hoard/flat-copy", 2)), "library_root_id": 2},
    ]

    assert rejected_local_album_paths(entries) == {}


def test_scoped_postgres_membership_labels_only_proven_copies_never_a_mixed_folder():
    # The strict multi-album folder rule owns "Mixed album metadata in one folder" (2026-11-24); the membership
    # twin labels a file only when it is a proven copy outside its album's folder.
    sql = local_album_membership_ctes_sql(scope_album_key=True)

    assert "Duplicate track outside album folder" in sql
    assert "Mixed album metadata in one folder" not in sql


def test_multidisc_copy_keeps_all_discs_in_its_own_source():
    sources = _sources(
        _track("main/original/CD1", disc_number=1),
        _track("main/original/CD2", disc_number=2),
        _track("hoard/copy", duration_seconds=360),
    )

    assert len(sources) == 2
    original = next(source for source in sources if Path(source["folder_path"]).name == "original")
    assert [track["disc_number"] for track in original["tracks"]] == [1, 2]


def test_separate_edition_records_cross_reference_all_duplicate_sources():
    tracks = [_track("main/original"), _track("hoard/copy", edition="Deluxe")]
    entries = {str(track.path): {**asdict(track), "path": str(track.path)} for track in tracks}

    albums = build_albums_from_file_cache(entries)

    assert len(albums) == 2, "Duplicate linking must not erase distinct edition records"
    for album in albums:
        assert len(get_album_duplicate_sources(album)) == 2
        assert len(album.tracks) == 1, "Linking duplicate copies must preserve the album's own queue"


def test_release_type_misfiled_as_edition_does_not_create_a_second_card():
    tracks = [
        _track("main/original", number, album="Edge of Eternity")
        for number in range(1, 3)
    ] + [
        _track("hoard/copy", number, album="Edge of Eternity", edition="EP")
        for number in range(1, 3)
    ]

    albums = build_albums_from_file_cache({str(track.path): asdict(track) for track in tracks})

    assert len(albums) == 1
    assert albums[0].edition is None
    assert len(albums[0].tracks) == 4
    assert albums[0].total_duration_seconds == 720
    assert len(get_album_duplicate_sources(albums[0])) == 2


def test_optional_leading_article_variant_does_not_create_a_second_card():
    tracks = [
        _track("main/original", number, album="The Serpent's Egg")
        for number in range(1, 3)
    ] + [
        _track("hoard/copy", number, album="Serpent's Egg")
        for number in range(1, 3)
    ]

    albums = build_albums_from_file_cache({str(track.path): asdict(track) for track in tracks})

    assert len(albums) == 1
    assert albums[0].name == "The Serpent's Egg"
    assert len(get_album_duplicate_sources(albums[0])) == 2


def test_article_variant_joins_an_existing_multi_source_duplicate_card():
    tracks = [
        _track(folder, number, album=album)
        for folder, album in (
            ("main/original", "The Serpent's Egg"),
            ("hoard/exact-copy", "The Serpent's Egg"),
            ("arrivals/article-variant", "Serpent's Egg"),
        )
        for number in range(1, 3)
    ]

    albums = build_albums_from_file_cache({str(track.path): asdict(track) for track in tracks})

    assert len(albums) == 1
    assert len(get_album_duplicate_sources(albums[0])) == 3


def test_punctuation_and_diacritic_variants_do_not_create_a_second_card():
    tracks = [
        _track(
            "main/original",
            number,
            album="Kivenpyörittäjä — Tales and Travels",
            title="Suomenmaa (Samba da Finlandia)" if number == 1 else "Hääpolska",
        )
        for number in range(1, 3)
    ] + [
        _track(
            "hoard/tag-variant",
            number,
            album="Kivenpyörittäjä - Tales And Travels -",
            title="Suomenmaa (Samba da Finlândia)" if number == 1 else "Hääpolska",
        )
        for number in range(1, 3)
    ]

    albums = build_albums_from_file_cache({str(track.path): asdict(track) for track in tracks})

    assert len(albums) == 1
    assert albums[0].name == "Kivenpyörittäjä — Tales and Travels"
    assert len(get_album_duplicate_sources(albums[0])) == 2


def test_case_and_diacritic_duplicate_keeps_both_nine_track_source_tags(tmp_path):
    original_tag = "Non Al Denaro Non all'amore Nè Al Cielo"
    variant_tag = "Non al denaro non all'amore né al cielo"
    tracks = [
        _track(
            tmp_path / folder,
            number,
            album=album_tag,
            title=f"Track {number}",
        )
        for folder, album_tag in (
            ("original", original_tag),
            ("tag-variant", variant_tag),
        )
        for number in range(1, 10)
    ]
    for track in tracks:
        track.path.parent.mkdir(parents=True, exist_ok=True)
        track.path.write_bytes(f"sentinel:{track.path.name}".encode())
    original_file_state = {
        path: (path.read_bytes(), path.stat().st_mtime_ns)
        for path in tmp_path.rglob("*.flac")
    }
    file_cache = {str(track.path): asdict(track) for track in tracks}
    original_cache_tags = {
        path: entry["album"]
        for path, entry in file_cache.items()
    }

    albums = build_albums_from_file_cache(file_cache)

    assert len(albums) == 1
    sources = get_album_duplicate_sources(albums[0])
    assert len(sources) == 2
    assert [source["track_count"] for source in sources] == [9, 9]
    assert [len(source["tracks"]) for source in sources] == [9, 9]
    assert {
        Path(source["folder_path"]): (
            frozenset(Path(track["path"]) for track in source["tracks"]),
            frozenset(track["album"] for track in source["tracks"]),
        )
        for source in sources
    } == {
        tmp_path / "original": (
            frozenset((tmp_path / "original").glob("*.flac")),
            frozenset({original_tag}),
        ),
        tmp_path / "tag-variant": (
            frozenset((tmp_path / "tag-variant").glob("*.flac")),
            frozenset({variant_tag}),
        ),
    }
    assert {
        path: entry["album"]
        for path, entry in file_cache.items()
    } == original_cache_tags
    assert {
        path: (path.read_bytes(), path.stat().st_mtime_ns)
        for path in tmp_path.rglob("*.flac")
    } == original_file_state


def test_incomplete_copy_uses_complete_source_for_card_and_keeps_both_sources():
    tracks = [
        _track(
            "main/complete",
            number,
            album="Touch the Sky: Volume II",
            title=f"Movement {number}",
        )
        for number in range(1, 12)
    ] + [
        _track(
            "hoard/incomplete",
            number,
            album="Touch The Sky - Volume II",
            title=f"Movement {number}",
        )
        for number in range(1, 12)
        if number != 6
    ]

    albums = build_albums_from_file_cache({str(track.path): asdict(track) for track in tracks})

    assert len(albums) == 1
    assert albums[0].name == "Touch the Sky: Volume II"
    assert len(albums[0].tracks) == 11
    assert {Path(track.path).parent for track in albums[0].tracks} == {Path("main/complete")}
    assert sorted(source["track_count"] for source in get_album_duplicate_sources(albums[0])) == [10, 11]


def test_multiple_incomplete_copies_remain_visible_without_entering_the_card_queue():
    tracks = [
        _track("main/complete", number, album="Touch the Sky: Volume II")
        for number in range(1, 12)
    ] + [
        _track(folder, number, album=album)
        for folder, album, missing in (
            ("hoard/incomplete-a", "Touch The Sky - Volume II", 6),
            ("arrivals/incomplete-b", "Touch The Sky — Volume II", 7),
        )
        for number in range(1, 12)
        if number != missing
    ]

    albums = build_albums_from_file_cache({str(track.path): asdict(track) for track in tracks})

    assert len(albums) == 1
    assert len(albums[0].tracks) == 11
    assert sorted(source["track_count"] for source in get_album_duplicate_sources(albums[0])) == [10, 10, 11]


def test_leading_article_variant_with_different_track_evidence_stays_separate():
    tracks = [
        _track("main/original", album="The Serpent's Egg"),
        _track("hoard/copy", album="Serpent's Egg", duration_seconds=240),
    ]

    albums = build_albums_from_file_cache({str(track.path): asdict(track) for track in tracks})

    assert len(albums) == 2


def test_leading_article_variant_with_conflicting_release_dates_stays_separate():
    tracks = [
        _track("main/original", album="The Serpent's Egg", release_date="1988-10-24"),
        _track("hoard/reissue", album="Serpent's Egg", release_date="2008-06-02"),
    ]

    albums = build_albums_from_file_cache({str(track.path): asdict(track) for track in tracks})

    assert len(albums) == 2


def test_postgres_projection_uses_album_identity_not_repeated_track_ids():
    from music_app.services.library_browse_postgres import _duplicate_sources_from_rows

    rows = [
        {"album_key": "original", "album_title": "Album One", "album_metadata": {"album_artist": "Artist One"},
         "file_private_path": "main/original/01.flac", "file_entry": asdict(_track("main/original"))},
        {"album_key": "deluxe", "album_title": "Album One", "album_metadata": {"album_artist": "Artist One"},
         "file_private_path": "hoard/copy/01.flac", "file_entry": asdict(_track("hoard/copy", edition="Deluxe", duration_seconds=240))},
    ]
    sources = _duplicate_sources_from_rows(rows)
    assert set(sources) == {"original", "deluxe"}
    assert len(sources["original"]["duplicate_sources"]) == 2
    assert sources["original"]["has_duplicate_files"] is True
    rows[1]["file_entry"]["year"] = 2002
    assert all(not item["has_duplicate_files"] for item in _duplicate_sources_from_rows(rows).values())


def test_postgres_projection_keeps_article_variant_sources_on_the_canonical_card():
    from music_app.services.library_browse_postgres import _duplicate_sources_from_rows

    rows = [
        {
            "album_key": "canonical",
            "album_title": "The Serpent's Egg",
            "album_metadata": {"album_artist": "Artist One"},
            "file_private_path": str(track.path),
            "file_entry": asdict(track),
            "duration_seconds": track.duration_seconds,
        }
        for track in [
            *(
                _track("main/original", number, album="The Serpent's Egg")
                for number in range(1, 3)
            ),
            *(
                _track("hoard/article-variant", number, album="Serpent's Egg")
                for number in range(1, 3)
            ),
        ]
    ]

    result = _duplicate_sources_from_rows(rows)["canonical"]

    assert result["has_duplicate_files"] is True
    assert len(result["duplicate_sources"]) == 2


def test_postgres_projection_keeps_punctuation_variant_sources_on_the_canonical_card():
    from music_app.services.library_browse_postgres import _duplicate_sources_from_rows

    rows = [
        {
            "album_key": "canonical",
            "album_title": "Kivenpyörittäjä — Tales and Travels",
            "album_metadata": {"album_artist": "Juha Kujanpää"},
            "file_private_path": str(track.path),
            "file_entry": asdict(track),
            "duration_seconds": track.duration_seconds,
        }
        for track in [
            *(
            _track(
                "main/original",
                number,
                album_artist="Juha Kujanpää",
                album="Kivenpyörittäjä — Tales and Travels",
                title="Suomenmaa (Samba da Finlandia)" if number == 1 else "Hääpolska",
            )
            for number in range(1, 3)
            ),
            *(
            _track(
                "hoard/tag-variant",
                number,
                album_artist="Juha Kujanpää",
                album="Kivenpyörittäjä - Tales And Travels -",
                title="Suomenmaa (Samba da Finlândia)" if number == 1 else "Hääpolska",
            )
            for number in range(1, 3)
            ),
        ]
    ]

    result = _duplicate_sources_from_rows(rows)["canonical"]

    assert result["has_duplicate_files"] is True
    assert len(result["duplicate_sources"]) == 2


def test_duplicate_projection_excludes_rejected_sources_without_changing_diagnostic_rows():
    from copy import deepcopy
    from music_app.services.library_browse_postgres import _duplicate_sources_from_rows

    tracks = [
        _track(folder, number)
        for folder in ("main/Album/CD1", "hoard/Complete copy/CD1")
        for number in (1, 2)
    ]
    tracks.extend([
        _track("main/Orphan", 1, track_number=45),
        _track("main/Random songs", 1),
        _track("main/Random songs", 2, album="Other Album"),
    ])
    rows = [
        {"album_key": "album", "file_private_path": str(track.path),
         "file_entry": asdict(track), "duration_seconds": track.duration_seconds}
        for track in tracks
    ]
    original_rows = deepcopy(rows)
    sources = _duplicate_sources_from_rows(rows)["album"]["duplicate_sources"]

    assert {source["folder_path"] for source in sources} == {
        str(Path("main/Album")), str(Path("hoard/Complete copy")),
    }
    assert [source["track_count"] for source in sources] == [2, 2]
    assert rows == original_rows, "Diagnostic projection must retain rejected physical files"


@pytest.mark.parametrize("excluded_field, excluded_value", [
    ("local_album_membership_problem", "Duplicate track outside album folder"),
    ("exception_type", "single"),
])
def test_duplicate_projection_respects_persisted_loose_membership_in_partial_row_set(excluded_field, excluded_value):
    from music_app.services.library_browse_postgres import _duplicate_sources_from_rows

    rows = [
        {"album_key": "album", "file_private_path": str(track.path),
         "file_entry": asdict(track), "duration_seconds": track.duration_seconds}
        for track in (_track("main/Album"), _track("hoard/Complete copy"), _track("main/Orphan"))
    ]
    rows[-1]["file_entry"][excluded_field] = excluded_value
    sources = _duplicate_sources_from_rows(rows)["album"]["duplicate_sources"]
    assert {source["folder_path"] for source in sources} == {
        str(Path("main/Album")), str(Path("hoard/Complete copy")),
    }


@pytest.mark.parametrize("clear_source", ["row", "entry"])
def test_duplicate_projection_respects_authoritative_cleared_membership_marker(clear_source):
    from music_app.services.library_browse_postgres import _duplicate_sources_from_rows

    rows = [
        {"album_key": "album", "file_private_path": str(track.path),
         "file_entry": asdict(track), "duration_seconds": track.duration_seconds}
        for track in (_track("main/Album"), _track("hoard/Complete copy"))
    ]
    rows[-1]["file_entry"]["local_album_membership_problem"] = "Duplicate track outside album folder"
    entries = None
    if clear_source == "row":
        rows[-1]["local_album_membership_problem"] = None
    else:
        entry = {**rows[-1]["file_entry"], "local_album_membership_problem": None}
        entries = {rows[-1]["file_private_path"]: entry}
    sources = _duplicate_sources_from_rows(rows, file_entries_by_path=entries)["album"]["duplicate_sources"]
    assert {source["folder_path"] for source in sources} == {
        str(Path("main/Album")), str(Path("hoard/Complete copy")),
    }


def test_a_different_year_does_not_hide_a_valid_duplicate_subgroup():
    sources = _sources(_track("main/original"), _track("hoard/copy"), _track("main/reissue", year=2002))
    assert len(sources) == 2
    assert {source["folder_path"] for source in sources} == {str(Path("main/original")), str(Path("hoard/copy"))}


def test_postgres_projection_cannot_infer_duplicate_identity_from_missing_scan_tags():
    from music_app.services.library_browse_postgres import _duplicate_sources_from_rows

    rows = [{"album_key": key, "album_title": "Album One", "artist_name": "Artist One",
             "album_release_year": 2001, "file_private_path": path}
            for key, path in [("one", "main/original/1.flac"), ("two", "hoard/copy/1.flac")]]
    assert all(not result["has_duplicate_files"] for result in _duplicate_sources_from_rows(rows).values())


@pytest.mark.parametrize("can_read_paths", [False, True])
def test_duplicate_source_paths_require_explicit_path_read_permission(monkeypatch, can_read_paths):
    from music_app.routes import api_read_asgi_routes as routes

    monkeypatch.setattr(routes, "allowed_actions_for_request", lambda *args: SimpleNamespace(as_payload=lambda: {"library.paths.read": can_read_paths}))
    source = {"folder_path": "private/copy", "tracks": [{"path": "private/copy/one.flac"}]}
    payload = {"has_duplicate_files": True, "duplicate_sources": [source]}
    routes._project_missing_album_actions_for_request(SimpleNamespace(), payload)
    assert payload["has_duplicate_files"] is True
    assert payload["duplicate_sources"] == ([source] if can_read_paths else [])
    if not can_read_paths:
        assert payload["duplicate_source_count"] == 1


@pytest.mark.parametrize("can_read_paths", [False, True])
def test_loose_track_display_paths_require_path_read_permission(monkeypatch, can_read_paths):
    from music_app.routes import api_read_asgi_routes as routes

    monkeypatch.setattr(routes, "allowed_actions_for_request", lambda *args: SimpleNamespace(as_payload=lambda: {"library.paths.read": can_read_paths}))
    payload = {
        "non_album_tracks": [{"path": "D:/Music/A/one.flac", "display_path": "A/one.flac", "title": "One"}],
        "library_non_album_tracks": [{"path": "D:/Music/B/two.flac", "display_path": "B/two.flac", "title": "Two"}],
    }
    routes._project_missing_album_actions_for_request(SimpleNamespace(), payload)
    for key in ("non_album_tracks", "library_non_album_tracks"):
        track = payload[key][0]
        assert ("display_path" in track) is can_read_paths
        assert track["title"] and track["path"], "playback identity and title stay intact"


def test_partial_duplicate_group_preserves_all_own_source_categories():
    tracks = [
        _track("main/one", library_root_category="main_library_roots"),
        _track("hoard/two", library_root_category="hoarding_library_roots"),
        _track("arrivals/other-year", year=2002, library_root_category="new_arrivals_roots"),
    ]
    albums = build_albums_from_file_cache({str(track.path): asdict(track) for track in tracks})
    assert len(albums) == 2
    albums_by_year = {album.year: album for album in albums}
    assert set(albums_by_year) == {2001, 2002}
    assert set(albums_by_year[2001].root_provenance["categories"]) == {"main_library", "hoard"}
    assert set(albums_by_year[2002].root_provenance["categories"]) == {"new_arrivals"}


def test_year_distinct_release_uses_the_bucket_year_when_its_first_track_has_none():
    tracks = [
        _track("main/original", year=None),
        _track("main/original", 2),
        _track("main/reissue", year=2002),
        _track("main/reissue", 2, year=2002),
    ]

    albums = build_albums_from_file_cache({str(track.path): asdict(track) for track in tracks})

    assert {album.year for album in albums} == {2001, 2002}
    assert {album.key.rsplit("::year::", 1)[-1] for album in albums} == {"2001", "2002"}


def test_conflicting_year_bucket_does_not_merge_into_resolved_release():
    tracks = [
        _track("main/clean"),
        _track("main/clean", 2),
        _track("main/clean", 3, year=None),
        _track("main/conflicting", 4),
        _track("main/conflicting", 5, year=2002),
    ]

    albums = build_albums_from_file_cache({str(track.path): asdict(track) for track in tracks})

    assert len(albums) == 2
    albums_by_key = {album.key.rsplit("::year::", 1)[-1]: album for album in albums}
    assert set(albums_by_key) == {"2001", "unresolved"}
    assert albums_by_key["2001"].year == 2001
    assert albums_by_key["unresolved"].year is None
    assert {track.year for track in albums_by_key["unresolved"].tracks} == {2001, 2002}


@pytest.mark.parametrize(
    ("duplicate_track_count", "expected_categories"),
    [
        (1, {"main_library"}),
        (2, {"main_library"}),
        (3, {"main_library", "hoard"}),
        (4, {"main_library", "hoard"}),
    ],
)
def test_linked_duplicate_source_category_requires_strict_majority_track_coverage(
    duplicate_track_count,
    expected_categories,
):
    main_tracks = [
        _track(
            "main/album",
            number,
            library_root_id=1,
            library_root_category="main_library_roots",
        )
        for number in range(1, 5)
    ]
    duplicate_tracks = [
        _track(
            "hoard/loose-copy",
            number,
            library_root_id=2,
            library_root_category="hoarding_library_roots",
        )
        for number in range(1, duplicate_track_count + 1)
    ]
    albums = [
        Album(key="main", name="Album One", album_artist="Artist One", tracks=main_tracks),
        Album(key="loose", name="Album One", album_artist="Artist One", tracks=duplicate_tracks),
    ]

    _link_duplicate_album_sources(albums)

    assert len(get_album_duplicate_sources(albums[0])) == 2
    assert set(albums[0].root_provenance["categories"]) == expected_categories


def test_membership_does_not_build_track_signatures_without_competing_sources(monkeypatch):
    from music_app.services import album_local_membership as membership

    entries = [
        {**asdict(_track(f"main/album-{album}", number, album=f"Album {album}")), "library_root_id": 1}
        for album in range(50) for number in range(1, 13)
    ]

    def unnecessary_signature(_value):
        pytest.fail("A single physical source cannot be a strict subset of another source")

    monkeypatch.setattr(membership, "_duration", unnecessary_signature)
    assert membership.rejected_local_album_paths(entries) == {}


def test_membership_derives_physical_root_once_for_sibling_files(monkeypatch):
    from music_app.services import album_local_membership as membership

    entries = [
        {**asdict(_track("main/album", number)), "library_root_id": 1}
        for number in range(1, 4)
    ]
    original = membership.physical_album_root
    calls = []

    def counted_physical_album_root(path):
        calls.append(path)
        return original(path)

    def repeated_folder_derivation(_path):
        pytest.fail("Memo identity must not repeat PurePath folder derivation")

    monkeypatch.setattr(membership, "physical_album_root", counted_physical_album_root)
    monkeypatch.setattr(membership, "physical_album_folder", repeated_folder_derivation)

    assert membership.rejected_local_album_paths(entries) == {}
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/music/Artist/Album/01.flac", "/music/Artist/Album"),
        (r"C:\Music\Artist\Album\01.flac", r"c:\music\artist\album"),
        (r"\\Server\Share\Artist\Album\01.flac", r"\\server\share\artist\album"),
        (r"C:Artist\Album\01.flac", r"c:artist\album"),
        ("/music/Artist/Album/", "/music/Artist"),
        ("C:\\Music\\Artist\\Album\\", r"c:\music\artist"),
        ("/music/Artist/Album/CD1/01.flac", "/music/Artist/Album"),
        (r"C:\Music\Artist\Album\Disc 02\01.flac", r"c:\music\artist\album"),
    ],
)
def test_physical_album_root_preserves_path_style_and_disc_folder_parity(path, expected):
    assert physical_album_root(path) == expected


def test_membership_still_rejects_only_strict_subset_from_competing_sources():
    entries = [
        {**asdict(_track(folder, number)), "library_root_id": root}
        for folder, root, numbers in [("main/full", 1, (1, 2)),
                                    ("hoard/subset", 2, (1,)),
                                    ("arrivals/equal", 3, (1, 2))]
        for number in numbers
    ]
    assert rejected_local_album_paths(entries) == {
        str(Path("hoard/subset/01.flac")): "Duplicate track outside album folder",
    }


def test_membership_ignores_unknown_scanned_exception_text():
    entries = [
        {
            **asdict(_track(folder, number)),
            "library_root_id": root,
            "exception_type": "Unknown exception",
        }
        for folder, root, numbers in [("main/full", 1, (1, 2)), ("hoard/subset", 2, (1,))]
        for number in numbers
    ]

    assert rejected_local_album_paths(entries) == {
        str(Path("hoard/subset/01.flac")): "Duplicate track outside album folder",
    }


def _copy_folder_library(root=1):
    """Three albums in their own folders; a copy folder holds some of their songs, and a real
    multi-album folder holds two albums whose songs exist nowhere else."""
    entries, copies, real = [], set(), set()
    for album_index, album in enumerate(("Album One", "Album Two", "Album Three"), start=1):
        for number in (1, 2, 3):
            track = _track(f"main/{album}", number, album=album, title=f"{album} song {number}",
                           duration_seconds=170 + album_index * 10 + number)
            entries.append({**asdict(track), "library_root_id": root})
        for number in (1, 2):
            copy = _track("main/Copied songs", number, album=album, title=f"{album} song {number}",
                          duration_seconds=170 + album_index * 10 + number,
                          path=Path("main/Copied songs") / f"{album_index}-{number:02d}.flac")
            entries.append({**asdict(copy), "library_root_id": root})
            copies.add(str(copy.path))
    for album in ("Soundtrack A", "Soundtrack B"):
        for number in (1, 2):
            track = _track("main/Soundtracks", number, album=album, title=f"{album} theme {number}",
                           path=Path("main/Soundtracks") / f"{album[-1]}-{number:02d}.flac")
            entries.append({**asdict(track), "library_root_id": root})
            real.add(str(track.path))
    return entries, copies, real


def test_a_copy_folder_keeps_every_copy_as_a_duplicate_track():
    """Owner (2026-11-24): songs copied into a folder of random tracks are duplicates of their album's
    tracks. A folder holding several albums never turns a proven copy into a mixed-folder problem."""
    entries, copies, real = _copy_folder_library()

    rejected = rejected_local_album_paths(entries)

    assert rejected == {path: "Duplicate track outside album folder" for path in copies}
    assert not real & set(rejected), "a real multi-album folder's songs exist nowhere else"


def test_loose_partial_copy_in_the_artist_folder_is_flagged_not_a_copy_of_the_album_folder():
    """DUP-COUNT-01 (owner, 2026-12-06): ДДТ «Прекрасная Любовь» 2007 holds the full album in its folder
    and ten of its tracks loose in the artist folder. Owner, 2026-12-09: a strict subset of an album's tracks
    outside the album folder is not a copy; its files are only flagged "Duplicate track outside album folder".
    The album is its folder's 15 tracks with no second copy, never 25 tracks."""
    tags = {"artist": "ДДТ", "album_artist": "ДДТ", "album": "Прекрасная Любовь", "year": 2007}
    album_folder = [_track("music/ДДТ/2007 - Прекрасная любовь", number, **tags) for number in range(1, 16)]
    loose = [_track("music/ДДТ", number, **tags) for number in (1, 2, 5, 6, 8, 10, 11, 12, 13, 15)]
    file_cache = {
        str(track.path): {**asdict(track), "path": str(track.path), "library_root_id": "root-1"}
        for track in (*album_folder, *loose)
    }

    assert rejected_local_album_paths(file_cache.values()) == {
        str(track.path): "Duplicate track outside album folder" for track in loose
    }
    [album] = build_albums_from_file_cache(file_cache, set())
    assert sorted(str(track.path) for track in album.tracks) == sorted(str(track.path) for track in album_folder)
    assert get_album_duplicate_sources(album) == []


def _copy_beside_a_two_disc_album(copy_folder, copy_numbers, *, root="root-1", extra=()):
    """Vesper Quay's "Lantern Coast" 2014: disc 1 (tracks 1-8) and a bonus disc 2 (tracks 9-11) in its folder,
    and a copy of some of its songs in ``copy_folder``."""
    tags = {"artist": "Vesper Quay", "album_artist": "Vesper Quay", "album": "Lantern Coast", "year": 2014}
    main = [_track(f"music/Vesper Quay/2014 - Lantern Coast/Disc {1 if number <= 8 else 2}", number,
                   title=f"Coast song {number}", duration_seconds=200 + number, **tags) for number in range(1, 12)]
    copy = [_track(copy_folder, number, title=f"Coast song {number}", duration_seconds=200 + number, **tags)
            for number in copy_numbers]
    file_cache = {str(track.path): {**asdict(track), "path": str(track.path), "library_root_id": root}
                  for track in (*main, *copy, *extra)}
    return file_cache, main, copy


@pytest.mark.parametrize("copy_folder,copy_numbers", [
    ("music/Vesper Quay/Lantern Coast (copy)", range(1, 9)),
    ("hoard/Vesper Quay - Lantern Coast", range(1, 11)),
    ("hoard/Vesper Quay - Lantern Coast/CD1", range(1, 9)),
])
def test_a_folder_holding_only_part_of_one_albums_songs_is_its_duplicate_copy_not_loose_tracks(
        copy_folder, copy_numbers):
    """A folder whose tracks all belong to one album is a copy of that album, complete or not, like a whole
    copy: a single-disc copy beside a two-disc album, or a copy short of the bonus tracks, is no loose track."""
    file_cache, main, copy = _copy_beside_a_two_disc_album(copy_folder, copy_numbers)

    assert rejected_local_album_paths(file_cache.values()) == {}
    [album] = build_albums_from_file_cache(file_cache, set())
    assert sorted(str(track.path) for track in album.tracks) == sorted(str(track.path) for track in (*main, *copy))


def test_an_ep_folder_of_three_of_an_albums_songs_numbered_on_its_own_loses_the_loose_label():
    """Three of the album's songs (its 1, 7 and 8) numbered 1 to 3 in a folder of their own: no loose track."""
    file_cache, main, _copy = _copy_beside_a_two_disc_album("hoard/EPs/2014 - Lantern Coast [EP]", ())
    ep = []
    for number, song in enumerate((1, 7, 8), start=1):
        track = _track("hoard/EPs/2014 - Lantern Coast [EP]", number, title=f"Coast song {song}",
                       duration_seconds=200 + song, artist="Vesper Quay", album_artist="Vesper Quay",
                       album="Lantern Coast", year=2014)
        ep.append(track)
        file_cache[str(track.path)] = {**asdict(track), "path": str(track.path), "library_root_id": "root-1"}

    assert rejected_local_album_paths(file_cache.values()) == {}


def test_part_of_an_albums_songs_in_a_folder_of_other_albums_songs_stays_a_duplicate_track_outside_its_folder():
    other = [_track("hoard/Mixtape", number, album=f"Other {number}", artist=f"Band {number}",
                    album_artist=f"Band {number}", title=f"Other song {number}", path=Path("hoard/Mixtape") /
                    f"other-{number}.flac") for number in (1, 2)]
    file_cache, _main, copy = _copy_beside_a_two_disc_album("hoard/Mixtape", (3, 4), extra=other)

    assert rejected_local_album_paths(file_cache.values()) == {
        str(track.path): "Duplicate track outside album folder" for track in copy}


def test_one_of_an_albums_songs_alone_in_a_folder_stays_a_duplicate_track_outside_its_folder():
    file_cache, _main, copy = _copy_beside_a_two_disc_album("hoard/Lantern single", (5,))

    assert rejected_local_album_paths(file_cache.values()) == {
        str(copy[0].path): "Duplicate track outside album folder"}


@pytest.mark.parametrize("same_file", [True, False])
def test_two_paths_of_one_stored_file_are_one_copy_not_a_duplicate(same_file):
    """Design 2026-12-08, section 6: duplicate grouping keys on the stored file identity first."""
    from music_app.services.library_browse_postgres import _duplicate_sources_from_rows

    original, linked = _track("main/original", edition="main"), _track("hoard/linked", edition="linked")
    rows = [
        {
            "album_key": key, "file_private_path": str(track.path), "file_entry": asdict(track),
            "duration_seconds": track.duration_seconds, "file_volume_id": 7,
            "file_object_id": 99 if same_file else object_id,
        }
        for key, track, object_id in [("main", original, 99), ("linked", linked, 100)]
    ]
    sources = _duplicate_sources_from_rows(rows).get("main", {}).get("duplicate_sources") or []
    assert bool(sources) is not same_file


def test_folders_with_completely_different_tracklists_are_never_duplicates():
    # The duplicate check reads tracklists: same tags, year and positions, but no song in common, is no copy.
    left = [_track("main/original", number, title=f"First song {number}") for number in range(1, 6)]
    right = [_track("hoard/other", number, title=f"Second song {number}") for number in range(1, 6)]
    assert _sources(*left, *right) == []
    # One shared song makes them copies of one album again.
    right[2] = _track("hoard/other", 3, title="First song 3")
    assert len(_sources(*left, *right)) == 2


def test_a_stray_copy_linked_to_its_album_is_its_duplicate_whatever_label_its_file_carries():
    # A one-file copy among unrelated files is labelled a loose track, yet its link (stray_duplicate_of) names the
    # album whose song it copies: that album lists the copy as a duplicate file.
    from music_app.services.library_browse_postgres import _duplicate_sources_from_rows

    album = [_track("main/Kale Ensemble - Fen Ash", number, title=title) for number, title in
             enumerate(("Saltwind", "Amberline", "Murmel"), start=1)]
    stray = _track("hoard/Kale Ensemble (loose)", 1, title="Saltwind", disc_number=1)
    stray_entry = {**asdict(stray), "edition": "Saltwind",
                   "local_album_membership_problem": "Single track in a folder of unrelated tracks"}
    rows = [
        *({"album_id": 1, "album_key": "album", "file_private_path": str(track.path), "file_entry": asdict(track),
           "duration_seconds": track.duration_seconds} for track in album),
        {"album_id": 2, "album_key": "album::saltwind", "file_private_path": str(stray.path),
         "file_entry": stray_entry, "duration_seconds": stray.duration_seconds,
         "stray_duplicate_of": {"album_id": 1, "album_key": "album"}},
    ]

    projections = _duplicate_sources_from_rows(rows)

    assert projections["album"]["has_duplicate_files"] is True
    # The copy is its album's duplicate too: its own result keeps the mark, as before it was linked.
    assert projections["album::saltwind"]["has_duplicate_files"] is True


def test_two_equal_albums_one_folded_into_the_other_both_keep_their_duplicate_mark():
    """Two one-file copies of one album: the equal-copies rule folds one into the other, and each still reads as
    the other's duplicate."""
    from music_app.services.library_browse_postgres import _duplicate_sources_from_rows

    first, second = _track("main/Pair/One", 1, title="01"), _track("main/Pair/Two", 1, title="01")
    rows = [
        {"album_id": 1, "album_key": "pair::same release", "file_private_path": str(first.path),
         "file_entry": asdict(first), "duration_seconds": first.duration_seconds},
        {"album_id": 2, "album_key": "pair::same release::2", "file_private_path": str(second.path),
         "file_entry": asdict(second), "duration_seconds": second.duration_seconds,
         "stray_duplicate_of": {"album_id": 1, "album_key": "pair::same release"}},
    ]

    projections = _duplicate_sources_from_rows(rows)

    assert [projections[key]["has_duplicate_files"] for key in ("pair::same release", "pair::same release::2")] == [
        True, True]
