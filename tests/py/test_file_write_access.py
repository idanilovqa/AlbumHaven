from __future__ import annotations

import os
import stat
import sys

import pytest

from music_app.services import cover_workflow
from music_app.services.file_write_access import clear_read_only_flag

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="the read-only flag is a Windows file attribute")


def _read_only(path) -> bool:
    return not os.stat(path).st_mode & stat.S_IWRITE


@windows_only
def test_clearing_the_flag_makes_only_that_file_writable(tmp_path):
    target = tmp_path / "01 - Song.mp3"
    neighbour = tmp_path / "02 - Song.mp3"
    for path in (target, neighbour):
        path.write_bytes(b"audio")
        os.chmod(path, stat.S_IREAD)

    assert clear_read_only_flag(target) is True

    assert not _read_only(target)
    target.write_bytes(b"edited")
    # Nothing else in the folder changes.
    assert _read_only(neighbour)
    os.chmod(neighbour, stat.S_IWRITE | stat.S_IREAD)


def test_a_writable_or_missing_file_is_left_as_it_is(tmp_path):
    writable = tmp_path / "cover.jpg"
    writable.write_bytes(b"jpg")

    assert clear_read_only_flag(writable) is False
    assert clear_read_only_flag(tmp_path / "missing.jpg") is False


@windows_only
def test_a_cover_save_replaces_a_read_only_cover_file(tmp_path):
    cover = tmp_path / "cover.jpg"
    cover.write_bytes(b"old-cover")
    os.chmod(cover, stat.S_IREAD)

    cover_workflow._atomic_replace_file_bytes(cover, b"better-cover")

    assert cover.read_bytes() == b"better-cover"


@windows_only
def test_a_tag_edit_saves_a_read_only_audio_file(tmp_path, monkeypatch):
    from music_app.services import metadata

    track = tmp_path / "01 - The Healing Room.mp3"
    track.write_bytes(b"audio")
    os.chmod(track, stat.S_IREAD)
    stored: dict[str, list[str]] = {"title": ["Old Title"]}

    class FakeAudio(dict):
        tags = {}

        def save(self):
            # A real save writes into the file, which Windows refuses while it is read-only.
            with open(track, "r+b") as handle:
                handle.write(b"AUDIO")
            stored.update(self)

    monkeypatch.setattr(metadata, "MutagenFile", lambda _path, **_kwargs: FakeAudio(stored))

    changed, _fields = metadata.apply_text_repairs_to_file(track, {"title": "The Healing Room"})

    assert changed is True
    assert stored["title"] == ["The Healing Room"]
