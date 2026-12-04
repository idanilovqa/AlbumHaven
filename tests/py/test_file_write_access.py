from __future__ import annotations

import logging
import os
import stat
import sys
import threading

import pytest

from music_app.services import cover_workflow, file_write_access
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


def _hold_open(path):
    """Open ``path`` the way Python does on Windows: without letting others replace it."""
    return open(path, "rb")


@windows_only
def test_a_cover_save_waits_for_a_program_that_holds_the_cover_for_a_moment(tmp_path):
    cover = tmp_path / "cover.jpg"
    cover.write_bytes(b"old-cover")
    holder = _hold_open(cover)
    threading.Timer(0.2, holder.close).start()

    cover_workflow._atomic_replace_file_bytes(cover, b"better-cover")

    assert holder.closed
    assert cover.read_bytes() == b"better-cover"
    assert [path.name for path in tmp_path.iterdir()] == ["cover.jpg"]


@windows_only
def test_a_cover_held_open_throughout_fails_and_names_the_program(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(file_write_access, "_REPLACE_RETRY_DELAYS_SECONDS", (0.01, 0.01))
    cover = tmp_path / "cover.jpg"
    cover.write_bytes(b"old-cover")

    with _hold_open(cover), caplog.at_level(logging.WARNING, logger=file_write_access.__name__):
        with pytest.raises(PermissionError):
            cover_workflow._atomic_replace_file_bytes(cover, b"better-cover")

    assert cover.read_bytes() == b"old-cover"
    assert [path.name for path in tmp_path.iterdir()] == ["cover.jpg"]
    (warning,) = [record.getMessage() for record in caplog.records]
    assert f"pid={os.getpid()}" in warning
