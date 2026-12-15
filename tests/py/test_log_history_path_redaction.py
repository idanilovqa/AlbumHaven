"""Log History never shows a filesystem path, even one with spaces embedded bare in an error."""
from __future__ import annotations

import pytest

from music_app.services.log_history import _normalize_log_history_item, _sanitize_text

PATH_PARTS = ("media root", "Synthetic Artist", "Two Song Album", "01 - First Song Here.mp3")
POSIX_PATH = "/srv/" + "/".join(PATH_PARTS)
WINDOWS_PATH = "D:\\" + "\\".join(PATH_PARTS)
UNC_PATH = "\\\\server\\" + "\\".join(PATH_PARTS)


def media_write_error(path: str) -> str:
    # The shape edit_workflows records for a failed media write, with its compensation suffix.
    failure = OSError(21, "Is a directory", path)
    return f"Failed to repair {path}: {failure}; media compensation also failed: {path}: {failure}"


@pytest.mark.parametrize("path", [POSIX_PATH, WINDOWS_PATH, UNC_PATH], ids=["posix", "windows", "unc"])
def test_media_write_error_keeps_no_fragment_of_a_path_with_spaces(path):
    redacted = _sanitize_text(media_write_error(path))

    for part in PATH_PARTS:
        assert part not in redacted
    assert redacted == (
        "Failed to repair [path]: [Errno 21] Is a directory: [path]; "
        "media compensation also failed: [path]: [Errno 21] Is a directory: [path]"
    )


@pytest.mark.parametrize("path", [POSIX_PATH, WINDOWS_PATH], ids=["posix", "windows"])
def test_a_bare_path_with_spaces_at_the_end_of_an_error_is_redacted(path):
    redacted = _sanitize_text(f"Track path no longer matches the planned source folder: {path}")

    assert redacted == "Track path no longer matches the planned source folder: [path]"


@pytest.mark.parametrize("text", [
    "Retried 3 / 5 times, and/or skipped: see the album card.",
    "Spotify answered 429; retry in 30 s.",
    "Album Synthetic Artist - Two Song Album was not found.",
])
def test_text_without_a_path_is_kept(text):
    assert _sanitize_text(text) == text


@pytest.mark.parametrize("path", [POSIX_PATH, WINDOWS_PATH, UNC_PATH], ids=["posix", "windows", "unc"])
def test_a_failed_file_is_shown_by_its_name_and_never_by_its_folders(path):
    """EDIT-TAGS-MISSING-FILE (owner, 2026-12-07): Log History names the file a save could not write. Only the
    file name is kept, even when a caller passes the whole path."""
    item = _normalize_log_history_item({"action": "Tag edit failed", "file_names": [path, "", 7]})

    assert item["file_names"] == ["01 - First Song Here.mp3"]
    for part in PATH_PARTS[:-1]:
        assert part not in repr(item)


def test_file_names_are_bounded():
    item = _normalize_log_history_item({"file_names": [f"{index:03d} {'x' * 400}.mp3" for index in range(200)]})

    assert len(item["file_names"]) == 50
    assert all(len(name) <= 255 for name in item["file_names"])


@pytest.mark.parametrize("path", [POSIX_PATH, WINDOWS_PATH, UNC_PATH], ids=["posix", "windows", "unc"])
def test_a_track_that_was_not_saved_keeps_its_file_name_and_reason_only(path):
    """EDIT-TAGS-PARTIAL-SAVE (owner, 2026-12-08): Log History says which tracks did not save and why, by file name
    only."""
    item = _normalize_log_history_item({"action": "Tag edit failed", "failed_files": [
        {"name": path, "reason": f"the file is missing at {path}"}, {"name": ""}, "bad", {"name": 7},
    ]})

    assert item["failed_files"] == [{"name": "01 - First Song Here.mp3", "reason": "the file is missing at [path]"}]
    for part in PATH_PARTS[:-1]:
        assert part not in repr(item)


def test_failed_files_are_bounded():
    item = _normalize_log_history_item({"failed_files": [
        {"name": f"{index:03d} {'x' * 400}.mp3", "reason": "r" * 400} for index in range(200)
    ]})

    assert len(item["failed_files"]) == 50
    assert all(len(failed["name"]) <= 255 and len(failed["reason"]) <= 200 for failed in item["failed_files"])
