"""Owner (2026-12-01, FEAT-DUP-004 option A, widened the same day): one album folder holding two or more files
at the same disc, track number and title, within a duration tolerance, holds duplicate copies, in any format
and any number (FLAC and MP3, several MP3s, MP3 and WAV, MP3 and OGG). Each format is one copy, several files
of one format are told apart by file-name order, and a whole-disc image matching a copy's total (a CUE image:
CUE virtual tracks are a follow-on feature) is its own copy. Album Details shows each copy as a
"Copy N · FORMAT" tab with one row per track; numbering, play order, totals and counts are per copy."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from music_app.models.library import Album, Track
from music_app.services import library as library_service
from music_app.services.library import (
    COPY_DURATION_TOLERANCE_SECONDS,
    album_to_dict,
    disc_folder_number,
    get_album_duplicate_sources,
)
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_saved_duplicate_results import library  # noqa: F401 (live fixture)

FOLDER = Path("Music") / "10cc" / "How Dare You!"
SONGS = (("How Dare You", 253), ("Lazy Ways", 259), ("I Wanna Rule the World", 239))


def _track(name, number, title, duration, *, folder=FOLDER, disc=1):
    return Track(
        path=folder / name, title=title, track_number=number, disc_number=disc, duration_seconds=duration,
        album="How Dare You!", album_artist="10cc", artist="10cc", year=1976,
    )


def _copy(extension, *, shift=0, name="{number:02d} {title}.{extension}"):
    return [
        _track(name.format(number=number, title=title, extension=extension), number, title, duration + shift)
        for number, (title, duration) in enumerate(SONGS, start=1)
    ]


def _sources(tracks):
    return get_album_duplicate_sources(Album(key="10cc::how dare you!", name="How Dare You!", album_artist="10cc",
                                             tracks=list(tracks)))


def _summary(sources):
    return [
        (source.get("copy_format"), [Path(track["path"]).name for track in source["tracks"]],
         source["total_duration_seconds"])
        for source in sources
    ]


def test_flac_and_mp3_of_one_album_in_one_folder_are_two_copies_with_their_own_tracks_and_totals():
    sources = _sources([*_copy("mp3"), *_copy("flac", shift=1)])

    assert [source.get("copy_format") for source in sources] == ["FLAC", "MP3"]
    assert [source["track_count"] for source in sources] == [3, 3]
    assert [source["total_duration_seconds"] for source in sources] == [754, 751], "each copy totals once"
    for source, extension in zip(sources, ("flac", "mp3")):
        assert [track["track_number"] for track in source["tracks"]] == [1, 2, 3], "one row per track"
        assert {Path(track["path"]).suffix for track in source["tracks"]} == {f".{extension}"}
    assert {source["folder_path"] for source in sources} == {str(FOLDER)}, "one folder"


@pytest.mark.parametrize("extensions,expected", [
    (("mp3", "wav"), ["MP3", "WAV"]),
    (("mp3", "ogg"), ["MP3", "OGG"]),
    (("mp3", "ogg", "wav"), ["MP3", "OGG", "WAV"]),
], ids=["mp3-wav", "mp3-ogg", "three-formats"])
def test_any_audio_format_pair_is_a_copy_per_format(extensions, expected):
    sources = _sources([track for extension in extensions for track in _copy(extension)])

    assert [source.get("copy_format") for source in sources] == expected
    assert all(source["track_count"] == 3 for source in sources)


def test_several_files_of_one_format_are_copies_in_file_name_order():
    first = _copy("mp3")
    second = _copy("mp3", name="{number:02d} {title} (1).{extension}")

    sources = _sources([*second, *first])

    assert _summary(sources) == [
        ("MP3", [Path(track.path).name for track in second], 751),
        ("MP3", [Path(track.path).name for track in first], 751),
    ], "'01 X (1).mp3' sorts before '01 X.mp3' by file name, so it is copy 1 at every position"


def test_mixed_formats_and_repeated_files_combine_format_then_copy_order():
    sources = _sources([*_copy("mp3"), *_copy("mp3", name="{number:02d} {title} copy.{extension}"),
                        *_copy("flac")])

    assert [source.get("copy_format") for source in sources] == ["FLAC", "MP3", "MP3"]
    assert all(source["track_count"] == 3 for source in sources)


def test_a_whole_disc_image_matching_a_copys_total_is_its_own_cue_image_copy():
    image = _track("How Dare You!.flac", None, "How Dare You!", 751)

    sources = _sources([*_copy("mp3"), image])

    assert _summary(sources) == [
        ("MP3", [Path(track.path).name for track in _copy("mp3")], 751),
        ("CUE image", ["How Dare You!.flac"], 751),
    ], "the image stays one row: CUE virtual tracks are a follow-on feature"


@pytest.mark.parametrize("tracks", [
    pytest.param([*_copy("mp3")[:2], _track("03 Other.flac", 3, "Other", 239)], id="mixed-formats-no-overlap"),
    pytest.param([*_copy("mp3"), *[
        _track(Path(track.path).with_suffix(".flac").name, track.track_number, track.title,
               track.duration_seconds + COPY_DURATION_TOLERANCE_SECONDS + 1) for track in _copy("mp3")
    ]], id="durations-beyond-tolerance"),
    pytest.param([*_copy("mp3"), *[
        _track(Path(track.path).with_suffix(".flac").name, track.track_number, f"{track.title} (Live)",
               track.duration_seconds) for track in _copy("mp3")
    ]], id="different-titles"),
    pytest.param([*_copy("mp3"), _track("04 Long Finale.mp3", 4, "Long Finale", 751)], id="numbered-long-track"),
])
def test_a_folder_without_copies_shows_no_duplicates(tracks):
    assert _sources(tracks) == []


def test_copies_in_disc_subfolders_of_one_album_folder_count_per_disc():
    tracks = [
        _track(f"01 Song.{extension}", 1, "Song", 200, folder=FOLDER / f"CD{disc}", disc=disc)
        for disc in (1, 2) for extension in ("mp3", "flac")
    ]

    sources = _sources(tracks)

    assert [(source.get("copy_format"), source["track_count"]) for source in sources] == [("FLAC", 2), ("MP3", 2)]


# Sibling disc folders of one album folder are its discs, whatever their files' disc tags say: a disc of other
# versions of the first disc's songs (the same numbers, titles and lengths, and no disc tag) is no copy of it.
SET = Path("Music") / "Larkspur Profundo" / "The Lanterns Followed Us"
LANTERN_SONGS = [(f"Lantern Song {number}", 180 + number) for number in range(1, 16)]


def _disc_file(folder, number, title, duration, *, disc=None, extension="mp3"):
    return Track(
        path=SET / folder / f"{number:02d} {title}.{extension}", title=title, track_number=number, disc_number=disc,
        duration_seconds=duration, album="The Lanterns Followed Us", album_artist="Larkspur Profundo",
        artist="Larkspur Profundo", year=1995,
    )


def _disc(folder, songs=LANTERN_SONGS, **options):
    return [_disc_file(folder, number, title, duration, **options)
            for number, (title, duration) in enumerate(songs, start=1)]


def test_a_disc_folder_of_other_versions_without_a_disc_tag_is_no_copy_of_the_first_disc():
    instrumental = [*LANTERN_SONGS[:12], ("Lantern Song Thirteen", 193)]

    sources = get_album_duplicate_sources(Album(
        key="larkspur profundo::the lanterns followed us", name="The Lanterns Followed Us",
        album_artist="Larkspur Profundo", tracks=[
            *_disc("CD1 - The Lanterns Followed Us", disc=1),
            *_disc("CD2 - Acoustic Tracks", [(f"Porch Take {number}", 150 + number) for number in range(1, 5)]),
            *_disc("CD3 - Instrumental Tracks", instrumental),
        ]))

    assert sources == [], "three discs of one release, 15 + 4 + 13 files"


@pytest.mark.parametrize("folders,expected", [
    ((("FLAC", "flac"), ("MP3", "mp3")), [None, None]),
    ((("CD1 - The Lanterns Followed Us", "flac"), ("CD1 - The Lanterns Followed Us", "mp3")), ["FLAC", "MP3"]),
    ((("CD1", "flac"), ("CD1 (mp3)", "mp3")), ["FLAC", "MP3"]),
], ids=["a-folder-per-format", "two-formats-in-one-disc-folder", "the-same-disc-in-two-folders"])
def test_a_second_copy_of_one_disc_stays_a_copy(folders, expected):
    sources = get_album_duplicate_sources(Album(
        key="larkspur profundo::the lanterns followed us", name="The Lanterns Followed Us",
        album_artist="Larkspur Profundo",
        tracks=[track for folder, extension in folders for track in _disc(folder, extension=extension)]))

    assert [source.get("copy_format") for source in sources] == expected
    assert [source["track_count"] for source in sources] == [15, 15]


@pytest.mark.parametrize("folder,number", [
    ("CD1", 1), ("cd 2", 2), ("Disc 2", 2), ("Disk-3", 3), ("CD3 - Instrumental Tracks", 3),
    ("The Lanterns Followed Us", None), ("Recorded 1995", None), ("ABCD1", None),
])
def test_a_disc_folder_names_its_disc_number(folder, number):
    assert disc_folder_number(SET / folder / "01 Lantern Song 1.mp3") == number


@pytest.mark.parametrize("path", [
    None, "", "  ", ".", "..", "CD1", "CD1/", "CD1/song.flac", "CD1//song.flac", "./CD1/song.flac", "/CD1/song.flac",
    "Album/CD2/song.flac", "Album/CD2/song.flac/", "Album/CD2/./song.flac", "Album/CD1/../CD2/song.flac",
    "Album/CD1/..", "Album/CD1/../song.flac", "../CD3/song.flac", "../song.flac", " Album/CD4/song.flac ",
    "Album\\CD2\\song.flac", "Album\\CD1/song.flac", "M:\\CD1\\song.flac", "M:\\song.flac", "M:CD1\\song.flac",
    "\\\\server\\CD1\\song.flac", "\\\\server\\share\\CD2\\song.flac", "//server/share/CD2/song.flac", "//server/CD1/song.flac",
    "\\\\?\\M:\\Album\\CD5\\song.flac", Path("Album") / "CD6" / "song.flac",
])
def test_a_disc_folder_is_read_from_any_path_as_the_path_type_reads_it_without_building_one(path, monkeypatch):
    raw = str(path or "").strip()
    named = library_service._DISC_FOLDER_RE.search(Path(os.path.normpath(raw)).parent.name) if raw else None

    def built(*_args, **_kwargs):
        raise AssertionError("a Path for every song of a save")

    monkeypatch.setattr(library_service, "Path", built)
    assert disc_folder_number(path) == (int(named.group(1)) if named else None)


def test_the_songs_of_a_folder_share_one_reading_of_its_disc_number(monkeypatch):
    read = []
    monkeypatch.setattr(library_service, "disc_folder_number", lambda path: read.append(path) or disc_folder_number(path))

    get_album_duplicate_sources(Album(
        key="larkspur profundo::the lanterns followed us", name="The Lanterns Followed Us",
        album_artist="Larkspur Profundo", tracks=[*_disc("CD1", disc=1), *_disc("CD2", disc=1)]))

    assert [Path(path).parent.name for path in read] == ["CD1", "CD2"]


def test_folder_duplicates_keep_their_unlabelled_folder_tabs():
    sources = _sources([
        *_copy("mp3"),
        *[_track(Path(track.path).name, track.track_number, track.title, track.duration_seconds,
                 folder=Path("Hoard") / "How Dare You!") for track in _copy("mp3")],
    ])

    assert len(sources) == 2
    assert all("copy_format" not in source for source in sources)


def test_album_details_list_one_copy_with_its_own_count():
    album = Album(key="10cc::how dare you!", name="How Dare You!", album_artist="10cc",
                  tracks=[*_copy("mp3"), *_copy("flac", shift=1)])

    payload = album_to_dict(album)

    assert [Path(track["path"]).suffix for track in payload["tracks"]] == [".flac"] * 3
    assert [track["track_number"] for track in payload["tracks"]] == [1, 2, 3]
    assert [source["copy_format"] for source in payload["duplicate_sources"]] == ["FLAC", "MP3"]


# Real Postgres (throwaway database): the stored results, Album Details and the Problematic Files index.

def _copy_entries(library, extensions, *, album="Format Copies", name_suffix="", folder="Copies"):
    entries = []
    for extension in extensions:
        for number, (title, duration) in enumerate(SONGS, start=1):
            entry = library.album(folder, album, track=number)
            path = Path(entry["path"]).with_name(f"{number:02d} {title}{name_suffix}.{extension}")
            Path(entry["path"]).rename(path)
            entry.update(path=str(path), title=title, track_number=number, duration_seconds=duration)
            entries.append(entry)
    return entries


def _stored_result(library, entry):
    rows = library.sql("select result from library.album_duplicate_results where album_key = %s",
                       (library.key(entry),))
    return rows[0][0] if rows else {}


def _album_detail(library, entry):
    album_id = library.sql(
        """select tracks.album_id from library.local_track_files files
           join library.local_tracks tracks on tracks.id = files.track_id
           where files.private_path = %s""", (entry["path"],),
    )[0][0]
    return library.repository.build_album_detail_payload_by_id(album_id)


def _problematic_reasons(library, entry):
    from tests.py.test_problematic_albums import _indexed_problematic_items

    key = library.key(entry)
    return {reason for item in _indexed_problematic_items(library.url, limit=50) if item["key"] == key
            for reason in item["problem_reasons"]}


def test_live_flac_and_mp3_copies_store_the_marker_list_the_problem_and_show_one_copy(library):
    entries = _copy_entries(library, ("mp3", "flac"))
    library.seed(*entries)

    result = _stored_result(library, entries[0])
    assert result.get("has_duplicate_files") is True, "the card's Duplicate files marker"
    assert [(source["copy_format"], source["track_count"], source["total_duration_seconds"])
            for source in result["duplicate_sources"]] == [("FLAC", 3, 751), ("MP3", 3, 751)]

    detail = _album_detail(library, entries[0])
    assert [track["track_number"] for track in detail["tracks"]] == [1, 2, 3], "one row per track"
    assert {Path(track["path"]).suffix for track in detail["tracks"]} == {".flac"}
    assert [source["copy_format"] for source in detail["duplicate_sources"]] == ["FLAC", "MP3"]
    assert detail["total_duration_seconds"] == 751, "counted once"

    assert "Duplicate files" in _problematic_reasons(library, entries[0])


def test_live_a_copy_added_later_marks_only_its_album_through_the_per_album_update(library):
    mp3 = _copy_entries(library, ("mp3",))
    other = library.album("Other", "Untouched Release")
    library.seed(*mp3, other)
    assert _stored_result(library, mp3[0]) == {}

    flac = _copy_entries(library, ("flac",))
    library.seed(*mp3, *flac, other)

    assert _stored_result(library, mp3[0]).get("has_duplicate_files") is True
    assert _stored_result(library, other) == {}


@pytest.mark.parametrize("extensions,expected", [
    (("mp3", "mp3"), ["MP3", "MP3"]),
    (("mp3", "wav"), ["MP3", "WAV"]),
    (("mp3", "ogg"), ["MP3", "OGG"]),
], ids=["same-format", "mp3-wav", "mp3-ogg"])
def test_live_other_copy_layouts_store_one_copy_per_format_or_file(library, extensions, expected):
    entries = [
        entry for index, extension in enumerate(extensions)
        for entry in _copy_entries(library, (extension,), name_suffix=f" ({index})" if index else "")
    ]
    library.seed(*entries)

    result = _stored_result(library, entries[0])
    assert [source["copy_format"] for source in result["duplicate_sources"]] == expected
    assert all(source["track_count"] == 3 for source in result["duplicate_sources"])


def test_live_a_cue_image_beside_its_tracks_is_a_copy(library):
    entries = _copy_entries(library, ("mp3",))
    image = library.album("Copies", "Format Copies", track=9)
    path = Path(image["path"]).with_name("Format Copies.flac")
    Path(image["path"]).rename(path)
    image.update(path=str(path), title="Format Copies", track_number=None, duration_seconds=751)
    library.seed(*entries, image)

    result = _stored_result(library, entries[0])
    assert [(source["copy_format"], source["track_count"]) for source in result["duplicate_sources"]] == [
        ("MP3", 3), ("CUE image", 1),
    ]


# A folder holding a second file of only some tracks, untagged discs, one pair of names told apart and one title
# twice in different case at different numbers: the repeated tracks are still a copy, listed and stored.
PARTIAL_COPY = [(1, "Ash Song", 398, "Ash Song", 398), (2, "Winter Gate", 253, "Winter Gate", 253),
                (3, "384", 265, "384 Remix", 265), (4, "Bright Star", 225, "Bright Star", 225),
                (5, "Sun Rises", 306, "Sun Rises", 306), (6, "Short One", 99, "Short One", 99),
                (7, "Love Song", 342, "Love Song", 342), (8, "Letter", 260, "Letter", 259),
                (9, "Thunder", 272, "Thunder", 272), (10, "Tiz", 183, "Tiz", 183)]
PARTIAL_SINGLES = [(11, "Born", 282), (11, "Red Sun", 261), (12, "Red sun", 261), (13, "Paradise", 328),
                   (14, "Divided", 285), (15, "Cain", 317)]


def test_live_a_folder_repeating_only_some_tracks_lists_their_copies(library):
    entries = []
    files = [(f"{number:02d} {first}.mp3", number, first, first_s) for number, first, first_s, *_ in PARTIAL_COPY]
    files += [(f"{number:02d} {second} (1).mp3", number, second, second_s)
              for number, _, _, second, second_s in PARTIAL_COPY]
    files += [(f"{number:02d} {title}.mp3", number, title, seconds) for number, title, seconds in PARTIAL_SINGLES]
    for index, (name, number, title, seconds) in enumerate(files, start=1):
        entry = library.album("Partial", "Partial Copies", track=index)
        path = Path(entry["path"]).with_name(name)
        Path(entry["path"]).rename(path)
        entry.update(path=str(path), title=title, track_number=number, disc_number=None, duration_seconds=seconds)
        entries.append(entry)
    library.seed(*entries)

    result = _stored_result(library, entries[0])
    assert result.get("has_duplicate_files") is True
    assert sorted(source["track_count"] for source in result["duplicate_sources"]) == [9, 17]
    assert "Duplicate files" in _problematic_reasons(library, entries[0])


def _execute(library, statement, params=None):
    import psycopg

    with psycopg.connect(library.setup_url) as connection:
        connection.execute(statement, params)


def _covered_copies(library):
    """FLAC and MP3 copies in one covered album folder: duplicates are the album's only problem."""
    entries = _copy_entries(library, ("mp3", "flac"))
    cover = Path(entries[0]["path"]).with_name("cover.jpg")
    cover.write_bytes(b"cover fixture")
    for entry in entries:
        entry.update(cover_path=str(cover), local_cover_width=1200, local_cover_height=1200)
    library.seed(*entries)
    assert _problematic_reasons(library, entries[0]) == {"Duplicate files"}
    return entries


def _prepare(library):
    from music_app.services import problematic_index

    problematic_index.prepare_for_serving(library.repository)


def test_live_a_problematic_files_rebuild_lists_copies_one_folder_holds(library):
    """The whole-library rebuild evaluates an album whose stored duplicate result has copies, wherever they sit."""
    entries = _covered_copies(library)
    _execute(library, "delete from library.problematic_index_dirty_albums")
    _execute(library, "update library.problematic_index_state set builder_version = 'previous'")

    _prepare(library)

    assert _problematic_reasons(library, entries[0]) == {"Duplicate files"}


def test_live_a_duplicate_results_backfill_finding_new_copies_lists_their_album(library):
    """A new duplicate-results version that finds copies the previous one did not marks that album, by key, for
    its Problematic Files item: the stored result alone is not the item."""
    entries = _covered_copies(library)
    key = library.key(entries[0])
    # As the previous version left it: no copies stored, no item, no marks.
    _execute(library, "delete from library.album_duplicate_results where album_key = %s", (key,))
    _execute(library, """delete from library.problematic_index_items
                   where album_id = (select id from library.local_albums where album_key = %s)""", (key,))
    _execute(library, "delete from library.problematic_index_dirty_albums")
    _execute(library, "update library.album_duplicate_results_state set version = 'previous'")

    _prepare(library)

    assert _stored_result(library, entries[0]).get("has_duplicate_files") is True
    assert _problematic_reasons(library, entries[0]) == {"Duplicate files"}


def _repair(library):
    rows = library.sql("""select total, checked, marked, completed_at is not null as completed
                          from library.problematic_duplicate_item_repair""")
    return dict(zip(("total", "checked", "marked", "completed"), rows[0])) if rows else None


def test_live_the_one_time_repair_lists_copies_a_stored_result_holds_without_an_item(library):
    """An album left with copies in its stored duplicate result and no "Duplicate files" item (as an earlier
    version left it) is marked once, by key, and gets its item; an album already listed is not marked, and a
    completed repair never runs again."""
    entries = _covered_copies(library)
    listed = _copy_entries(library, ("mp3", "flac"), album="Listed Copies", folder="Listed")
    cover = Path(listed[0]["path"]).with_name("cover.jpg")
    cover.write_bytes(b"cover fixture")
    for entry in listed:
        entry.update(cover_path=str(cover), local_cover_width=1200, local_cover_height=1200)
    library.seed(*entries, *listed)
    assert _repair(library)["completed"], "a fresh library completes the repair with nothing to mark"
    # As an earlier version left it: the stored result has the copies, the item is gone, no marks.
    _execute(library, """delete from library.problematic_index_items
                         where album_id = (select id from library.local_albums where album_key = %s)""",
             (library.key(entries[0]),))
    _execute(library, "delete from library.problematic_index_dirty_albums")
    _execute(library, "delete from library.problematic_duplicate_item_repair")

    _prepare(library)

    assert _problematic_reasons(library, entries[0]) == {"Duplicate files"}
    assert _problematic_reasons(library, listed[0]) == {"Duplicate files"}
    assert _repair(library) == {"total": 2, "checked": 2, "marked": 1, "completed": True}

    # Completed: an item lost afterwards is no longer this repair's (a later change marks it).
    _execute(library, """delete from library.problematic_index_items
                         where album_id = (select id from library.local_albums where album_key = %s)""",
             (library.key(entries[0]),))
    _prepare(library)
    assert _problematic_reasons(library, entries[0]) == set()
    assert _repair(library) == {"total": 2, "checked": 2, "marked": 1, "completed": True}
