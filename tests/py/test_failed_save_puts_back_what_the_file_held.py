"""A tag save that fails as a whole gives its written files back the tags they held, not the library's reading of them.

The library's entry is no copy of the file: a title can come from the file's name, an album artist from the artist,
"3/12" is kept as 3, only the first of two genres is kept, and another program may have changed the file since.
Real files and the real reader and writer: a stand-in that keeps one text per field cannot show the difference."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from mutagen.easyid3 import EasyID3

from music_app.services import edit_workflows, metadata


def _mp3(path, tags):
    path.write_bytes((b"\xff\xfb\x90\x64" + bytes(413)) * 40)
    written = EasyID3()
    for name, values in tags.items():
        written[name] = values
    written.save(path)
    return path


def _held(path):
    tags = EasyID3(path)
    return {name: list(tags[name]) for name in tags.keys()}


def _failed_save(tmp_path, entry, first, repairs):
    """The first file is written, the second cannot be, so the save puts the first one back."""
    second = _mp3(tmp_path / "other.mp3", {"title": ["Other"]})

    def write(raw_path, wanted):
        if raw_path == str(second):
            raise RuntimeError("second write failed")
        changed, fields = metadata.apply_text_repairs_to_file(first, wanted)
        writes.append(dict(wanted))
        return raw_path, changed, fields

    writes = []
    _changed, _skipped, failure = edit_workflows._run_edit_jobs(
        album={"name": "Album", "album_artist": "Artist", "tracks": [{"path": str(first)}, {"path": str(second)}]},
        repair_jobs=[(str(first), entry, repairs), (str(second), {"path": str(second), "title": "Other"}, repairs)],
        config={},
        logger=SimpleNamespace(**dict.fromkeys(("info", "warning", "error", "exception"), lambda *_a, **_k: None)),
        apply_repairs_worker=write,
        update_cache_entry_after_repairs=lambda *_args: {},
        append_log_history=lambda *_args, **_kwargs: None,
        log_app_event=lambda *_args, **_kwargs: None,
        updated_file_cache={},
        action_name="Edit tags",
        failure_prefix="Failed to edit tags for",
        edit_write_workers=1,
    )
    assert writes and writes[0] == repairs, "the first file was written before the save failed"
    return failure


_FULL = {
    "title": ["Song"], "artist": ["Artist"], "albumartist": ["Artist"], "album": ["Album"], "genre": ["Rock"],
    "tracknumber": ["3"], "date": ["2001"],
}


@pytest.mark.parametrize(
    ("differs", "repairs"),
    [
        pytest.param({}, {"title": "New"}, id="a plain title"),
        pytest.param({"title": None}, {"title": "New"}, id="no title, shown by the file name"),
        pytest.param({"albumartist": None}, {"album_artist": "New"}, id="no album artist, shown by the artist"),
        pytest.param({"tracknumber": ["3/12"]}, {"track_number": "4"}, id="a track number with its total"),
        pytest.param({"genre": ["Rock", "Jazz"]}, {"genre": "New"}, id="two genres"),
        pytest.param({"artist": ["One", "Two"]}, {"artist": "New"}, id="two artists"),
        pytest.param({"date": ["2001-02-03"]}, {"year": "2010"}, id="a full date"),
    ],
)
def test_a_failed_save_puts_back_the_tags_the_file_held(tmp_path, differs, repairs):
    tags = {name: values for name, values in {**_FULL, **differs}.items() if values}
    first = _mp3(tmp_path / "03 Name of the file.mp3", tags)
    before = _held(first)

    failure = _failed_save(tmp_path, metadata._read_metadata_for_file(first), first, repairs)

    assert failure["edit_outcome"] == "failed_rolled_back"
    assert _held(first) == before


def test_a_failed_save_puts_back_a_title_another_program_wrote_after_the_library_read_the_file(tmp_path):
    first = _mp3(tmp_path / "03 Name of the file.mp3", _FULL)
    entry = metadata._read_metadata_for_file(first)
    _mp3(first, {**_FULL, "title": ["Written by another program"]})
    before = _held(first)

    _failed_save(tmp_path, entry, first, {"title": "New"})

    assert _held(first) == before
