"""Regression contracts for physical-file problems, independent of album tags."""

import re

import pytest

from music_app.services import library_browse_postgres as browse, metadata
from music_app.services.album_local_membership import missing_album_identity_tags


pytestmark = pytest.mark.usefixtures("whole_alias_maps_bridge")


def _row(*, compact=False):
    path = r"D:\Music\Artist\Album\01 - Track.flac"
    entry = {
        "path": path, "album": "Album", "album_artist": "Artist",
        "artist": "Artist", "title": "Track", "year": "2001",
        "track_number": 1, "disc_number": 1, "size": 1024,
    }
    row = {
        "album_id": 101, "album_key": "artist::album", "album_title": "Album",
        "album_release_year": 2001, "album_cover_path": r"D:\Music\Artist\Album\cover.jpg",
        "album_metadata": {"album_artist": "Artist", "artists": ["Artist"],
                           "local_cover_width": 1000, "local_cover_height": 1000},
        "artist_name": "Artist", "track_id": 501, "track_key": "track-1",
        "track_title": "Track", "disc_number": 1, "track_number": 1,
        "duration_seconds": 180, "file_private_path": path, "file_entry": entry,
        "file_library_root_id": 9, "file_size": 1024, "ignored_repair_keys": [],
        "separate_release_keys": [], "duplicate_file_count": 1,
    }
    if compact:
        row.pop("file_entry")
        row.update(file_entry_is_object=True, file_size=1024)
        row.update({f"file_{key}": entry[key] for key in
                    ("album", "album_artist", "artist", "title", "year", "track_number")})
    return row


# How a stored exclusion of the two labels before "Broken Files" can name them: by code, or by the label's text.
FORMER_BROKEN_FILE_CODES = ["empty-audio-file", "damaged-audio-file",
                            browse._encoded_problem_reason_identity("Empty audio file"),
                            browse._encoded_problem_reason_identity("Damaged audio file")]


def _payloads(row):
    album = browse._problematic_album_projection_payloads([row])[0]
    return (browse._problematic_album_summary_payload(album),
            browse._problematic_album_detail_payload(album))


@pytest.mark.parametrize("compact", [False, True])
@pytest.mark.parametrize("size,expected", [
    (0, True), (None, False), (1024, False),
    ("invalid", False), ("", False), (False, False), (-1, False),
])
def test_empty_audio_requires_known_zero_size_in_summary_and_detail(compact, size, expected):
    row = _row(compact=compact)
    row["file_size"] = size
    if not compact:
        row["file_entry"]["size"] = size
    summary, detail = _payloads(row)
    assert ("Broken Files" in (summary or {}).get("problem_reasons", [])) is expected
    assert ("Broken Files" in (detail or {}).get("problem_reasons", [])) is expected
    affected = [item for item in (detail or {}).get("track_problem_rows", [])
                if "Broken Files" in item["reasons"]]
    assert bool(affected) is expected
    if expected:
        assert [item["path"] for item in affected] == [row["file_private_path"]]


@pytest.mark.parametrize("compact", [False, True])
def test_missing_size_is_not_an_empty_audio_file(compact):
    row = _row(compact=compact)
    row.pop("file_size")
    if not compact:
        row["file_entry"].pop("size")
    for payload in _payloads(row):
        assert payload is None


@pytest.mark.parametrize("compact", [False, True])
def test_mixed_folder_survives_projection_of_only_one_album(compact):
    # The SQL context saw another persisted album in this physical folder;
    # the selected album's own tags are completely consistent.
    row = _row(compact=compact)
    row["file_mixed_album_folder"] = True
    summary, detail = _payloads(row)
    assert "Mixed album metadata in one folder" in summary["problem_reasons"]
    assert "Mixed album metadata in one folder" in detail["problem_reasons"]
    assert any("Mixed album metadata in one folder" in item["reasons"]
               for item in detail["track_problem_rows"])
    assert "Duplicate files" not in summary["problem_reasons"]


def test_compilation_artist_variation_does_not_create_mixed_folder_problem():
    row = _row()
    row["album_metadata"]["is_compilation"] = True
    row["file_entry"]["artist"] = "Guest Artist"
    row["file_mixed_album_folder"] = False
    for payload in _payloads(row):
        assert payload is None


@pytest.mark.parametrize("reason,code", [
    ("Broken Files", "empty-audio-file"),
    ("Mixed album metadata in one folder", "mixed-album-folder"),
])
def test_physical_problem_reasons_have_stable_exclusion_identities(reason, code):
    assert browse._PROBLEM_REASON_IDENTITY_CODES[reason] == code


@pytest.mark.parametrize("candidate_summary", [False, True])
def test_problem_projection_selects_cross_album_folder_context(candidate_summary):
    sql = browse._problematic_files_sql(candidate_summary=candidate_summary)
    assert "file_mixed_album_folder" in sql
    if candidate_summary:
        assert "file_size" in sql


@pytest.mark.parametrize("modes", [
    {}, {"candidate_summary": True, "selected_album_ids": True},
    {"targeted_problem_owners": True}, {"duplicate_candidates": True},
])
def test_targeted_physical_context_uses_normalized_folder_index_equality(modes):
    sql = " ".join(browse._problematic_files_sql(**modes).split()).lower()
    assert "physical_seed_folders as materialized" in sql
    assert "physical_folder_prefixes as" not in sql
    assert "= physical_seed_folders.physical_parent" in sql
    # The indexed folder expression, whatever alias qualifies the file column.
    assert re.search(r"library\.local_path_key\((\w+\.)?private_path\)", sql)
    assert "from selected_albums" in sql.split("physical_seed_folders as materialized", 1)[1]
    assert "physical_seed_folders.library_root_id" in sql
    assert "physical_seed_folders.library_id" in sql


@pytest.mark.parametrize("reason", ["Broken Files", "Mixed album metadata in one folder"])
def test_physical_reason_exclusion_round_trips_and_hides_only_exact_file(reason):
    row = _row()
    row["file_size"] = 0
    row["file_entry"]["size"] = 0
    row["file_mixed_album_folder"] = True
    path = row["file_private_path"]
    key = browse._problem_identity_row_key(path, reason, scope="file")
    rule = browse._utility_problem_ignore_payload({
        "ignored_repair_key": key, "file_private_path": path,
        "file_entry": row["file_entry"], "alias_to_canonical": {},
    })
    assert rule["row_key"] == key
    assert rule["problem_reason"] == reason
    assert rule["scope"] == "file"
    assert rule["path"] == path
    row["ignored_repair_keys"] = [key]
    _, detail = _payloads(row)
    assert all(reason not in item["reasons"] for item in detail["track_problem_rows"])
    other_reason = ({"Broken Files", "Mixed album metadata in one folder"} - {reason}).pop()
    assert any(other_reason in item["reasons"] for item in detail["track_problem_rows"])
    assert not browse._problem_reason_is_ignored({key}, path + ".other", reason, scope="file")


@pytest.mark.parametrize("reason", ["Broken Files", "Mixed album metadata in one folder"])
def test_physical_reason_album_exclusion_preserves_summary_detail_parity(reason):
    row = _row()
    row["file_size"] = 0
    row["file_entry"]["size"] = 0
    row["file_mixed_album_folder"] = True
    album = browse._problematic_album_projection_payloads([row])[0]
    identity = str(album.get("album_ref") or album["key"])
    row["ignored_repair_keys"] = [browse._problem_identity_row_key(identity, reason, scope="album")]
    for payload in _payloads(row):
        assert reason not in payload["problem_reasons"]


@pytest.mark.parametrize("canonical,cached,expected", [(0, 1024, True), (1024, 0, False), (None, 0, False)])
def test_canonical_file_size_controls_empty_detection(canonical, cached, expected):
    row = _row()
    row["file_size"] = canonical
    row["file_entry"]["size"] = cached
    for payload in _payloads(row):
        assert ("Broken Files" in (payload or {}).get("problem_reasons", [])) is expected


def test_repository_count_and_cached_items_follow_physical_reason_exclusion(monkeypatch):
    from types import SimpleNamespace
    from uuid import uuid4

    from music_app.services import rule_state_postgres

    class SnapshotConnection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params=None):
            if sql == rule_state_postgres._load_scoped_ignored_repair_intents_sql():
                # The pending Ignore intents read laid over each payload: no publication is holding one back.
                assert params == {"identities": sorted({row["album_key"], row["file_private_path"]})}
                return SimpleNamespace(fetchall=lambda: [])
            assert str(sql) in {
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY",
                "SET LOCAL work_mem = '16MB'", "SET LOCAL jit = off",
            }

    url = "postgresql://isolated-physical-count/" + uuid4().hex
    repository = browse.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": url}, connect=lambda *_args, **_kwargs: SnapshotConnection())
    row = _row()
    row["file_size"] = 0
    row["file_entry"]["size"] = 0
    monkeypatch.setattr(repository, "_load_problematic_file_rows", lambda **_kwargs: [row])
    monkeypatch.setattr(repository, "_load_missing_album_rows", lambda **_kwargs: [])
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **_kwargs: {})
    try:
        first = repository.build_problematic_files_payload()
        assert first["count"] == 1
        assert first["items"][0]["problem_reasons"] == ["Broken Files"]
        assert first["initial_detail"]["problem_reasons"] == ["Broken Files"]
        cached = repository.build_problematic_files_payload()
        assert cached["projection_cache_status"] == "evaluated"
        assert cached["count"] == 1
        row["ignored_repair_keys"] = [browse._problem_identity_row_key(
            row["file_private_path"], "Broken Files", scope="file")]
        browse.invalidate_postgres_utility_projection_cache(database_url=url, kinds=["problematic-files"])
        excluded = repository.build_problematic_files_payload()
        assert excluded["count"] == 0
        assert excluded["items"] == []
        assert excluded["initial_detail"] is None
    finally:
        browse.invalidate_postgres_utility_projection_cache(database_url=url)


@pytest.mark.parametrize("modes", [{"candidate_summary": True, "candidate_ids_only": True}, {},
                                   {"duplicate_candidates": True}])
def test_disc_container_is_computed_once_per_row_not_per_exception_pair(modes):
    sql = browse._problematic_files_sql(**modes)
    active_rows = sql.split("active_problem_rows as materialized (", 1)[1].split(
        "mixed_physical_folders as (", 1)[0]
    assert browse._physical_album_container_sql(
        "library.local_track_files.private_path"
    ) + " as physical_album_container" in active_rows
    exceptions = sql.split("exception_source_tracks as materialized (", 1)[1].split(
        "\n        ),", 1)[0]
    # Per-pair evaluation ran the regex over every exception/source pairing (129k on the scale fixture).
    assert "(cd|disc|disk)" not in exceptions
    assert "source_files.physical_album_container = exception_files.physical_album_container" in exceptions
    assert "source_files.library_root_id = exception_files.library_root_id" in exceptions
    assert "source_files.library_id = exception_files.library_id" in exceptions


def _unreadable_row(*, compact, tags_read=False, size=1024):
    """A file no audio was read from, its tags blank and its album without a year or a cover."""
    row = _row(compact=compact)
    row.update(file_size=size, album_title="", artist_name="", album_release_year=None, album_cover_path=None,
               track_number=None, track_title="01 - Track", duration_seconds=None,
               local_album_membership_problem="Missing artist and album")
    row["album_metadata"] = {}
    problem = {"cause": "HeaderNotFoundError", "tags_read": tags_read}
    blank = {"album": "", "album_artist": None, "artist": None, "title": "01 - Track", "year": None, "track_number": None}
    if compact:
        row.update({f"file_{key}": value for key, value in blank.items()})
        row["file_audio_read_problem"] = problem if size else None
    else:
        row["file_entry"].update(blank, duration_seconds=None, size=size, audio_read_problem=problem if size else None)
    return row


@pytest.mark.parametrize("compact", [False, True])
@pytest.mark.parametrize("size,reason,sentence", [
    (1024, "Broken Files", "The file is damaged."),
    (0, "Broken Files", "The file is empty."),
])
def test_a_file_nothing_can_be_played_from_shows_its_label_only(compact, size, reason, sentence):
    row = _unreadable_row(compact=compact, size=size)
    summary, detail = _payloads(row)
    assert summary["problem_reasons"] == detail["problem_reasons"] == [reason]
    assert detail["album_problem_rows"] == [] and detail["suggested_edits"] == []
    [problem_row] = detail["track_problem_rows"]
    assert problem_row["reasons"] == [reason]
    assert problem_row["problem_sentence"] == sentence
    assert row["file_private_path"] not in sentence


@pytest.mark.parametrize("compact", [False, True])
def test_a_damaged_file_whose_tags_were_read_stays_judged_by_them(compact):
    summary, detail = _payloads(_unreadable_row(compact=compact, tags_read=True))
    for payload in (summary, detail):
        assert {"Broken Files", "Missing year", "Missing cover art"} <= set(payload["problem_reasons"])


@pytest.mark.parametrize("compact", [False, True])
def test_a_missing_length_alone_is_not_damage(compact):
    row = _unreadable_row(compact=compact)
    row.pop("file_audio_read_problem", None)
    if not compact:
        row["file_entry"].pop("audio_read_problem")
    summary, _detail = _payloads(row)
    assert "Broken Files" not in summary["problem_reasons"]
    assert "Missing year" in summary["problem_reasons"]


@pytest.mark.parametrize("compact", [False, True])
def test_a_damaged_file_beside_readable_ones_hides_none_of_the_albums_problems(compact):
    damaged = _unreadable_row(compact=compact)
    damaged.update(track_id=502, track_key="track-2", file_private_path=damaged["file_private_path"].replace("01 - ", "02 - "))
    good = _row(compact=compact)
    good.update(album_cover_path=None, album_release_year=None)
    good["album_metadata"] = {"album_artist": "Artist"}
    shared = {key: good[key] for key in ("album_title", "album_release_year", "album_cover_path", "album_metadata",
                                         "artist_name")}
    damaged.update(shared)
    if not compact:
        damaged["file_entry"]["path"] = damaged["file_private_path"]
    detail = browse._problematic_album_detail_payload(
        browse._problematic_album_projection_payloads([good, damaged])[0])
    assert "Missing cover art" in detail["problem_reasons"]
    rows = {item["path"]: item for item in detail["track_problem_rows"]}
    assert rows[damaged["file_private_path"]]["reasons"] == ["Broken Files"]
    assert "problem_sentence" not in rows.get(good["file_private_path"], {})


def _row_read_from(path, *, compact):
    """The list's row of a file as a scan reads it now, with no cover."""
    entry = metadata.read_metadata_for_file(path)
    row = _unreadable_row(compact=compact)
    row.update(file_private_path=str(path), track_title=entry["title"], duration_seconds=entry["duration_seconds"],
               album_title=entry["album"], file_size=path.stat().st_size,
               local_album_membership_problem=missing_album_identity_tags(entry))
    if compact:
        row.update({f"file_{key}": entry[key] for key in ("album", "album_artist", "artist", "title", "year", "track_number")},
                   file_audio_read_problem=entry["audio_read_problem"])
    else:
        row["file_entry"] = {**entry, "path": str(path)}
    return row


@pytest.mark.parametrize("compact", [False, True])
def test_a_good_copy_in_the_place_of_a_damaged_file_gets_its_normal_labels_back(tmp_path, compact):
    path = tmp_path / "song.mp3"
    path.write_bytes(bytes(50_000))
    for payload in _payloads(_row_read_from(path, compact=compact)):
        assert payload["problem_reasons"] == ["Broken Files"]
    path.write_bytes((b"\xff\xfb\x90\x00" + bytes(413)) * 200)  # silent MPEG-1 Layer III, no tag
    for payload in _payloads(_row_read_from(path, compact=compact)):
        assert "Broken Files" not in payload["problem_reasons"]
        assert {"Missing artist and album", "Missing year", "Missing cover art"} <= set(payload["problem_reasons"])


@pytest.mark.parametrize("compact", [False, True])
def test_a_file_with_a_readable_tag_and_no_sound_keeps_its_tag_labels(tmp_path, compact):
    path = tmp_path / "song.mp3"
    item = (5).to_bytes(4, "little") + bytes(4) + b"Album\0Album"
    path.write_bytes(bytes(50_000) + item + b"APETAGEX" + (2000).to_bytes(4, "little")
                     + (len(item) + 32).to_bytes(4, "little") + (1).to_bytes(4, "little") + bytes(12))
    summary, detail = _payloads(_row_read_from(path, compact=compact))
    for payload in (summary, detail):
        assert {"Broken Files", "Missing artist", "Missing year"} <= set(payload["problem_reasons"])
    [row] = detail["track_problem_rows"]
    assert row["problem_sentence"] == "The file is damaged."


def test_an_excluded_damaged_file_does_not_list_its_blank_tags_instead():
    row = _unreadable_row(compact=True)
    detail = _payloads(row)[1]
    row["ignored_repair_keys"] = [detail["track_problem_rows"][0]["ignorable_reasons"][0]["row_key"]]
    assert _payloads(row) == (None, None)


@pytest.mark.parametrize("size", [0, 1024])
@pytest.mark.parametrize("code", FORMER_BROKEN_FILE_CODES)
def test_a_file_excluded_under_a_former_label_stays_excluded_and_its_rule_names_the_label(size, code):
    row = _unreadable_row(compact=True, size=size)
    path = row["file_private_path"]
    row["ignored_repair_keys"] = [f"{path}::problem-file::{code}"]
    assert _payloads(row) == (None, None)
    rule = browse._utility_problem_ignore_payload({
        "ignored_repair_key": row["ignored_repair_keys"][0], "file_private_path": path,
        "file_entry": {"path": path}, "alias_to_canonical": {},
    })
    # The rule keeps its own key, which is what putting the file back deletes.
    assert (rule["problem_reason"], rule["row_key"]) == ("Broken Files", row["ignored_repair_keys"][0])
    row["ignored_repair_keys"] = [f"{path}.other::problem-file::{code}"]
    assert _payloads(row)[0]["problem_reasons"] == ["Broken Files"]


@pytest.mark.parametrize("former", ["Empty audio file", "Damaged audio file"])
def test_a_filter_saved_under_a_former_label_finds_the_broken_files(former):
    assert browse._problematic_filter_reason(former) == "Broken Files"


def _misread(name):
    """A UTF-8 name read as Latin-1, as some copying programs leave it."""
    return name.encode("utf-8").decode("latin-1")


@pytest.mark.parametrize("broken,beside,found", [
    ("01 - Harbor Lights.mp3", ["01 Harbor Lights.mp3"], ["01 Harbor Lights.mp3"]),
    ("02 - " + _misread("Я") + ".mp3", ["02 - Я.mp3"], ["02 - Я.mp3"]),
    ("03 " + _misread("Рассвет") + ".mp3", ["03 - Рассвет.flac"], ["03 - Рассвет.flac"]),
    ("1-01 Harbor Lights.mp3", ["2-01 Harbor Lights.mp3", "1-01 - Harbor Lights.flac"], ["1-01 - Harbor Lights.flac"]),
    # Nothing beside it, another song of that number, two songs of that number, another number, or no number at all.
    ("01 - Harbor Lights.mp3", [], None),
    ("01 - Harbor Lights.mp3", ["01 Morning Bell.mp3"], None),
    ("01 - Harbor Lights.mp3", ["01 Harbor Lights.mp3", "01 Morning Bell.mp3"], None),
    ("01 - Harbor Lights.mp3", ["02 Harbor Lights.mp3"], None),
    ("Harbor Lights.mp3", ["Harbor Lights.flac"], None),
])
def test_a_broken_file_is_paired_by_the_number_and_title_of_the_two_file_names(broken, beside, found):
    from music_app.services.broken_file_copies import files_of_the_same_song

    folder = "D:\\Music\\Strays\\"
    pairs = files_of_the_same_song([folder + broken], [folder + name for name in [broken, *beside]])
    assert pairs == ({folder + broken: [folder + name for name in found]} if found else {})


class _FolderReads:
    """Answers the pairing's two reads; ``good`` holds each file's state."""

    def __init__(self, good):
        self.good, self.reads = good, 0

    def execute(self, sql, params):
        self.reads += 1
        names = "scan_physical_parent as folder" in sql
        rows = [{"root_id": 1, "folder": "d:/music/strays", "path": path} for path in self.good] if names else [
            {"path": path, "entry": {"title": "Tag Title", "album": "Good Album", "bitrate": 320000}, "good": self.good[path],
             "title": "Track", "duration_seconds": 200} for path in params["paths"]]
        return type("Cursor", (), {"fetchall": lambda _self: rows})()


@pytest.mark.parametrize("others,expected", [
    ({"01 Song.mp3": True}, "01 Song.mp3"),
    ({"01 Song.mp3": False}, None),                         # the file beside it is broken too
    ({"01 Song.mp3": True, "01. Song.mp3": False}, "01 Song.mp3"),
    ({"01 Song.mp3": True, "01 Song.flac": True}, None),    # two good files share number and title
])
def test_exactly_one_good_file_of_the_song_is_the_copy(others, expected):
    from music_app.services.broken_file_copies import load_good_copies

    folder, broken = "D:\\Music\\Strays\\", "D:\\Music\\Strays\\01 - Song.mp3"
    connection = _FolderReads({broken: False, **{folder + name: good for name, good in others.items()}})
    copies = load_good_copies(connection, [broken])
    assert {path: copy["path"] for path, copy in copies.items()} == ({broken: folder + expected} if expected else {})
    assert connection.reads <= 2
    assert load_good_copies(connection, []) == {} and connection.reads <= 2, "No broken file, no read."


def _good_copy():
    return {"path": r"D:\Music\Artist\Album\01 Track.flac", "title": "Track", "album": "Good Album", "artist": "Artist",
            "disc_number": None, "track_number": 1, "duration_seconds": 200, "bitrate": 900000}


@pytest.mark.parametrize("compact", [False, True])
def test_a_broken_file_with_a_good_copy_is_a_duplicate_too_and_names_it(compact):
    from music_app.services.duplicate_copy_review import project_duplicate_copy_review

    row = {**_unreadable_row(compact=compact, size=0), "good_copy": _good_copy()}
    summary, detail = _payloads(row)
    assert summary["problem_reasons"] == detail["problem_reasons"] == ["Broken Files", "Duplicate files"]
    [problem_row] = detail["track_problem_rows"]
    assert problem_row["reasons"] == ["Broken Files", "Duplicate files"]
    assert problem_row["problem_sentence"] == "The file is empty."
    broken, good = project_duplicate_copy_review(detail["duplicate_sources"], include_paths=True)
    assert [track["path"] for track in broken["tracks"]] == [row["file_private_path"]]
    assert [track["path"] for track in good["tracks"]] == [_good_copy()["path"]]
    assert good["album_title"] == "Good Album"
    # The row finds its other copy by disc, number and title.
    assert [[copy["tracks"][0][field] for field in ("disc_number", "track_number", "title")]
            for copy in (broken, good)] == [[None, 1, "Track"]] * 2
    assert not detail["has_duplicate_files"], "The album itself has no second copy."
    assert all(source["deletable"] is False for source in detail["duplicate_sources"])


def test_a_good_copy_marks_only_a_broken_file():
    assert _payloads({**_row(), "good_copy": _good_copy()}) == (None, None)


def test_an_excluded_broken_file_does_not_come_back_as_a_duplicate():
    row = {**_unreadable_row(compact=False, size=0), "good_copy": _good_copy()}
    row["ignored_repair_keys"] = [browse._problem_identity_row_key(row["file_private_path"], "Broken Files", scope="file")]
    assert _payloads(row) == (None, None)
