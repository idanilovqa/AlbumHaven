"""A tag save meets a file that another program holds, with real Windows handles: mutagen wraps the refusal in its own
error, so a stand-in that raises PermissionError directly passed over a retry that never ran."""
from __future__ import annotations

import ctypes
import subprocess
import sys
from ctypes import wintypes
from pathlib import Path
from collections import defaultdict
from threading import Timer, get_ident
from types import SimpleNamespace

import pytest
from mutagen import MutagenError
from mutagen.easyid3 import EasyID3

from music_app.services import edit_workflows, metadata
from music_app.services.held_tags import HeldTags
from music_app.services.media_write_reservations import MediaWriteReservation

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="only Windows refuses to open a held file")

_NOTHING, _READING = 0, 1
_READING_AND_WRITING = 3


def _mp3(path: Path) -> Path:
    path.write_bytes((b"\xff\xfb\x90\x64" + bytes(413)) * 40)
    metadata.apply_text_repairs_to_file(path, {"title": "Old"})
    return path


class _Hold:
    """Another program's open handle on the file, sharing only what `shares` says."""

    def __init__(self, path: Path, shares: int):
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._kernel32.CreateFileW.restype = wintypes.HANDLE
        self._kernel32.CreateFileW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
            wintypes.HANDLE,
        ]
        self._kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        self.handle = self._kernel32.CreateFileW(str(path), 0x80000000, shares, None, 3, 0, None)
        assert self.handle != wintypes.HANDLE(-1).value, ctypes.get_last_error()

    def lock_for_reading(self, offset: int = 0, count: int = 0xFFFFFFFF) -> None:
        """These bytes (every one, unless told) may be read by others and written by nobody."""
        overlapped = (ctypes.c_byte * 32)()
        ctypes.c_uint32.from_buffer(overlapped, 16).value = offset
        self._kernel32.LockFileEx.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        ]
        assert self._kernel32.LockFileEx(self.handle, 1, 0, count, 0, overlapped), ctypes.get_last_error()

    def release(self) -> None:
        handle, self.handle = self.handle, None
        if handle is not None:
            self._kernel32.CloseHandle(handle)


@pytest.fixture
def hold():
    holds = []

    def take(path, shares):
        holds.append(_Hold(path, shares))
        return holds[-1]

    yield take
    for held in holds:
        held.release()


@pytest.fixture
def writes(monkeypatch):
    """The paths handed to the real writer, one per try."""
    tried: list[str] = []

    def write(raw_path, repairs):
        tried.append(raw_path)
        return (raw_path, *metadata.apply_text_repairs_to_file(Path(raw_path), repairs))

    return SimpleNamespace(tried=tried, write=write)


@pytest.fixture
def pauses(monkeypatch):
    """The pauses each writer thread asked for; none is slept."""
    waited = defaultdict(list)
    monkeypatch.setattr(edit_workflows, "sleep", lambda seconds: waited[get_ident()].append(seconds))
    return waited


def _title(path: Path) -> str:
    return EasyID3(str(path))["title"][0]


def _held_lines(caplog) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.getMessage().startswith("Tag write needed")]


@pytest.mark.parametrize("shares, step", [(_NOTHING, "open"), (_READING, "save")])
def test_a_file_held_for_a_moment_is_written_once_it_is_free(tmp_path, hold, writes, caplog, shares, step):
    path = _mp3(tmp_path / "Example Private Title.mp3")
    holder = Timer(0.3, hold(path, shares).release)
    holder.start()
    reservation = MediaWriteReservation(None, [], {})
    with caplog.at_level("WARNING"):
        result = edit_workflows._write_media_tags(
            writes.write, reservation.verified_media_write, str(path), {}, {"title": "New"}, None,
        )
    holder.join()

    assert result == (str(path), True, ["title"]) and _title(path) == "New"
    (line,) = _held_lines(caplog)
    assert ": written, " in line and f"step={step} " in line
    assert line.endswith("error=PermissionError winerror=32 errno=13")
    assert "Private" not in line and tmp_path.name not in line


def test_a_free_file_is_written_once_and_logs_nothing(tmp_path, writes, caplog):
    path = _mp3(tmp_path / "01.mp3")
    with caplog.at_level("WARNING"):
        edit_workflows.write_media_tags_retrying_transient_errors(writes.write, str(path), {"title": "New"})
    assert writes.tried == [str(path)] and _held_lines(caplog) == []


def test_a_file_that_stays_held_fails_after_every_pause_with_its_old_tags(tmp_path, hold, writes, monkeypatch, caplog):
    path = _mp3(tmp_path / "01.mp3")
    held = hold(path, _READING)
    pauses = []
    monkeypatch.setattr(edit_workflows, "sleep", pauses.append)
    with caplog.at_level("WARNING"), pytest.raises(RuntimeError, match="Could not save tags for"):
        edit_workflows.write_media_tags_retrying_transient_errors(writes.write, str(path), {"title": "New"})
    held.release()

    assert len(writes.tried) == 5 and sum(pauses) == pytest.approx(3.0)
    assert _title(path) == "Old"
    (line,) = _held_lines(caplog)
    assert line.startswith("Tag write needed 5 tries: failed, step=save ")


def _save(paths, write, workers=2, history=None, **options):
    history = [] if history is None else history
    jobs = [(str(path), {
        "path": str(path), "title": "Old", "size": path.stat().st_size, "mtime": path.stat().st_mtime,
    }, {"title": "New"}) for path in paths]
    changed, _skipped, failure = edit_workflows._run_edit_jobs(
        album={"name": "Album", "album_artist": "Artist", "tracks": [{"path": str(path)} for path in paths]},
        repair_jobs=jobs, held_tags=edit_workflows.read_held_tags(jobs, workers),
        config={}, logger=SimpleNamespace(exception=lambda *_a, **_k: None, error=lambda *_a, **_k: None),
        apply_repairs_worker=write, update_cache_entry_after_repairs=lambda *_args: {},
        append_log_history=lambda _config, entry: history.append(entry), log_app_event=lambda *_a, **_k: None,
        updated_file_cache={}, action_name="Edit tags", failure_prefix="Failed to edit tags for",
        edit_write_workers=workers, **options,
    )
    return changed, failure


# Longer than the room an earlier write left, so the audio behind the tag has to move.
_LONG = "New " * 3000


def _break_off(hold, path: Path) -> None:
    """The file may be made longer; moving its audio then meets a locked byte."""
    hold(path, _READING_AND_WRITING).lock_for_reading(path.stat().st_size // 2, 1)


@pytest.mark.parametrize("files", [6, 40])
def test_an_album_of_held_files_waits_three_seconds_per_writer(tmp_path, hold, writes, pauses, files):
    paths = [_mp3(tmp_path / f"{index:02}.mp3") for index in range(files)]
    for path in paths:
        hold(path, _READING)

    changed, failure = _save(paths, writes.write)

    assert changed == [] and failure["failure_stage"] == "media_write"
    assert all(sum(waits) <= 3.0 + 1e-6 for waits in pauses.values()) and len(pauses) <= 2
    # Two files may wait at the same time: five tries each at most. Every other file has one.
    assert len(writes.tried) <= files + 8
    assert set(writes.tried) == {str(path) for path in paths}


@pytest.mark.parametrize("files", [6, 40])
def test_files_that_are_each_held_for_a_moment_wait_three_seconds_per_writer_together(
    tmp_path, hold, writes, pauses, files,
):
    """Each comes free after two pauses, so none is ever held for the whole time."""
    paths = [_mp3(tmp_path / f"{index:02}.mp3") for index in range(files)]
    holds = {str(path): hold(path, _READING) for path in paths}

    def write(raw_path, repairs):
        if writes.tried.count(raw_path) == 2:
            holds[raw_path].release()
        return writes.write(raw_path, repairs)

    changed, failure = _save(paths, write)

    assert all(sum(waits) <= 3.0 + 1e-6 for waits in pauses.values()) and len(pauses) <= 2
    # The files the wait lasted for are ready to be written; the others got one try and the save says so.
    assert set(writes.tried) == {str(path) for path in paths}
    assert (failure is None) == (len(changed) == files)


def test_a_refused_permission_fails_at_once(tmp_path, writes, caplog):
    path = _mp3(tmp_path / "01.mp3")
    everyone = "*S-1-1-0"
    subprocess.run(["icacls", str(path), "/deny", f"{everyone}:(WD)"], check=True, capture_output=True)
    try:
        with caplog.at_level("WARNING"), pytest.raises(RuntimeError, match="Could not save tags for"):
            edit_workflows.write_media_tags_retrying_transient_errors(writes.write, str(path), {"title": "New"})
    finally:
        subprocess.run(["icacls", str(path), "/remove:d", everyone], check=True, capture_output=True)
    assert writes.tried == [str(path)] and _held_lines(caplog) == []


def test_an_error_in_the_middle_of_a_save_is_not_repeated(tmp_path, hold, writes, caplog):
    """The file opens for writing and Windows refuses the write itself (33, a locked range)."""
    path = _mp3(tmp_path / "01.mp3")
    hold(path, _READING_AND_WRITING).lock_for_reading()
    with caplog.at_level("WARNING"), pytest.raises(RuntimeError, match="Could not save tags for"):
        edit_workflows.write_media_tags_retrying_transient_errors(writes.write, str(path), {"title": "New"})
    assert writes.tried == [str(path)] and _held_lines(caplog) == []


def test_a_write_error_while_putting_right_a_refused_open_is_not_repeated(tmp_path, hold, writes):
    """The error behind the write's own one names a file; the write itself broke off in the middle."""
    path = _mp3(tmp_path / "01.mp3")
    hold(path, _READING_AND_WRITING).lock_for_reading()
    try:
        raise PermissionError(13, "Permission denied", str(path))
    except PermissionError:
        with pytest.raises(RuntimeError, match="Could not save tags for"):
            edit_workflows.write_media_tags_retrying_transient_errors(writes.write, str(path), {"title": "New"})
    assert writes.tried == [str(path)]


def test_a_file_held_after_its_save_is_not_written_a_second_time(tmp_path, hold, writes, monkeypatch):
    path = _mp3(tmp_path / "01.mp3")
    open_tags = metadata.open_tag_file
    opened = []

    def hold_before_the_read_back(target, *, easy):
        opened.append(target)
        if len(opened) == 2:
            hold(path, _NOTHING)
        return open_tags(target, easy=easy)

    monkeypatch.setattr(metadata, "open_tag_file", hold_before_the_read_back)
    with pytest.raises(RuntimeError, match="Could not reopen tags for"):
        edit_workflows.write_media_tags_retrying_transient_errors(writes.write, str(path), {"title": "New"})
    assert writes.tried == [str(path)]


@pytest.mark.parametrize("refusals, tries, written", [(1, 2, True), (2, 2, False)])
def test_a_file_that_is_free_when_asked_gets_one_more_try_at_once(
    tmp_path, writes, monkeypatch, refusals, tries, written,
):
    path = _mp3(tmp_path / "01.mp3")
    left = [MutagenError(PermissionError(13, "Permission denied", str(path)))] * refusals

    def refuse(_path):
        if left:
            raise left.pop()

    monkeypatch.setattr(metadata, "clear_read_only_flag", refuse)
    monkeypatch.setattr(edit_workflows, "sleep", lambda _seconds: pytest.fail("no pause"))
    attempt = lambda: edit_workflows.write_media_tags_retrying_transient_errors(  # noqa: E731
        writes.write, str(path), {"title": "New"},
    )
    if written:
        assert attempt()[1] is True
    else:
        with pytest.raises(RuntimeError):
            attempt()
    assert len(writes.tried) == tries


def test_a_written_file_that_is_held_for_a_moment_is_still_put_back(tmp_path, hold, writes, caplog):
    """Another file of the save fails, and the restore of the written one meets a holder."""
    first, second = _mp3(tmp_path / "01.mp3"), _mp3(tmp_path / "02.mp3")
    holders = []

    def write(raw_path, repairs):
        if raw_path == str(second):
            holders.append(Timer(0.3, hold(first, _READING).release))
            holders[0].start()
            raise RuntimeError("second write failed")
        return writes.write(raw_path, repairs)

    with caplog.at_level("WARNING"):
        _changed, failure = _save([first, second], write, workers=1)
    holders[0].join()
    assert failure["edit_outcome"] == "failed_rolled_back" and _title(first) == "Old"
    (line,) = _held_lines(caplog)
    assert ": written, step=save " in line


def test_a_file_held_for_a_moment_before_the_save_is_read_once_it_is_free(tmp_path, hold):
    path = _mp3(tmp_path / "01.mp3")
    holder = Timer(0.3, hold(path, _NOTHING).release)
    holder.start()
    held = edit_workflows.read_held_tags([(str(path), {}, {"title": "New"})], 1)
    holder.join()

    assert held == {str(path): HeldTags({"title": ["Old"]}, {"title": "New"})}


def test_a_save_waits_no_longer_for_reading_and_writing_together_than_for_writing(tmp_path, hold, writes):
    """Free after two pauses of the read, then held again: the write has only the rest of the three seconds."""
    path = _mp3(tmp_path / "01.mp3")
    first = hold(path, _NOTHING)
    waited = []

    def pause(seconds):
        waited.append(seconds)
        if len(waited) == 2:
            first.release()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(edit_workflows, "sleep", pause)
        jobs = [(str(path), {"path": str(path), "title": "Old"}, {"title": "New"})]
        held = edit_workflows.read_held_tags(jobs, 1)
        assert held.wait_left == pytest.approx(3.0 - sum(waited)) and len(waited) == 2
        hold(path, _READING)
        patch.setattr(edit_workflows, "read_held_tags", lambda *_args: held)
        _changed, failure = _save([path], writes.write, workers=1)

    assert failure["failure_stage"] == "media_write" and _title(path) == "Old"
    assert sum(waited) == pytest.approx(3.0)


def test_a_file_that_cannot_be_read_before_the_save_is_neither_written_nor_put_back(
    tmp_path, hold, writes, pauses, monkeypatch,
):
    """The save could not put it back. The page says what it says of any file that cannot be written."""
    path, other = _mp3(tmp_path / "01.mp3"), _mp3(tmp_path / "02.mp3")
    size, modified = path.stat().st_size, path.stat().st_mtime
    held = hold(path, _NOTHING)
    put_back, put_back_tags = [], edit_workflows.put_back_tags_worker

    def noted(raw_path, tags):
        put_back.append(raw_path)
        put_back_tags(raw_path, tags)

    monkeypatch.setattr(edit_workflows, "put_back_tags_worker", noted)
    _changed, failure = _save([path, other], writes.write)
    held.release()

    assert (failure["edit_outcome"], failure["failure_stage"]) == ("failed_rolled_back", "media_write")
    assert writes.tried == put_back == [str(other)]
    assert _title(path) == _title(other) == "Old"
    assert (path.stat().st_size, path.stat().st_mtime) == (size, modified)


@pytest.mark.parametrize("partly", [False, True])
def test_a_write_that_broke_off_is_never_reported_as_put_back(tmp_path, hold, writes, partly):
    """The save fails as a whole, its other file is put back, and the person learns which file to check."""
    first, second = _mp3(tmp_path / "01.mp3"), _mp3(tmp_path / "02.mp3")
    size = second.stat().st_size

    def write(raw_path, repairs):
        if raw_path == str(second):
            _break_off(hold, second)
            repairs = {"title": _LONG}
        return writes.write(raw_path, repairs)

    history, left_alone = [], {}
    changed, failure = _save(
        [first, second], write, workers=1, history=history, left_alone=left_alone,
        **({"keep_saved_files": lambda _error: True} if partly else {}),
    )

    assert second.stat().st_size > size, "the write broke off after its first bytes"
    assert changed == [] and failure["edit_outcome"] == "recovery_pending"
    assert failure["failure_stage"] == "media_unfinished"
    assert failure["unfinished_tracks"] == [{"title": "Old", "file_name": "02.mp3"}]
    assert history[0]["failed_files"] == [{"name": "02.mp3", "reason": "the app could not finish writing the file"}]
    assert _title(first) == "Old" and writes.tried.count(str(second)) == 1
    assert left_alone == {str(second): "the app could not finish writing the file"}


def test_a_refused_write_that_changed_nothing_needs_no_putting_back(tmp_path, hold, writes):
    path = _mp3(tmp_path / "01.mp3")
    before = path.read_bytes()
    hold(path, _READING_AND_WRITING).lock_for_reading()

    _changed, failure = _save([path], writes.write)

    assert (failure["edit_outcome"], failure["failure_stage"]) == ("failed_rolled_back", "media_write")
    assert path.read_bytes() == before


@pytest.mark.parametrize("held_on, outcome, title", [(False, "failed_rolled_back", "Old"), (True, "recovery_pending", "New")])
def test_a_finished_write_that_cannot_be_read_back_is_put_back(
    tmp_path, hold, writes, pauses, monkeypatch, held_on, outcome, title,
):
    path = _mp3(tmp_path / "01.mp3")
    open_tags, opened, holds = metadata.open_tag_file, [], []

    def hold_before_the_read_back(target, *, easy):
        opened.append(target)
        if len(opened) == 1:  # the write takes the tags its save has opened
            holds.append(hold(path, _NOTHING))
            try:
                return open_tags(target, easy=easy)
            finally:
                if not held_on:
                    holds[0].release()
        return open_tags(target, easy=easy)

    monkeypatch.setattr(metadata, "open_tag_file", hold_before_the_read_back)
    _changed, failure = _save([path], writes.write)
    holds[0].release()

    assert (failure["edit_outcome"], failure["failure_stage"]) == (outcome, "media_write")
    assert _title(path) == title


def test_a_file_whose_putting_back_broke_off_is_named_too(tmp_path, hold, writes, monkeypatch):
    first, second = _mp3(tmp_path / "01.mp3"), _mp3(tmp_path / "02.mp3")

    def write(raw_path, repairs):
        if raw_path == str(second):
            raise RuntimeError("second write failed")
        return writes.write(raw_path, repairs)

    def put_back(raw_path, _held):
        _break_off(hold, first)
        writes.write(raw_path, {"title": _LONG})

    monkeypatch.setattr(edit_workflows, "put_back_tags_worker", put_back)
    history = []
    _changed, failure = _save([first, second], write, workers=1, history=history)

    assert (failure["edit_outcome"], failure["failure_stage"]) == ("recovery_pending", "media_unfinished")
    assert failure["unfinished_tracks"] == [{"title": "Old", "file_name": "01.mp3"}]
    assert history[0]["failed_files"] == [
        {"name": "01.mp3", "reason": "the app could not finish writing the file"},
        {"name": "02.mp3", "reason": "the file could not be written"},
    ]


@pytest.mark.parametrize("sharing", [_NOTHING, _READING], ids=["shut", "read only"])
@pytest.mark.parametrize("beside", [False, True], ids=["alone", "beside another"])
def test_a_file_another_program_changed_and_still_holds_counts_as_not_written(
    tmp_path, hold, writes, pauses, sharing, beside,
):
    """Its size and time are not the ones the library knows, but the app never got as far as writing it."""
    path, other = _mp3(tmp_path / "01.mp3"), _mp3(tmp_path / "02.mp3")
    left_by_the_other = []

    def write(raw_path, repairs):
        if raw_path == str(path) and not left_by_the_other:
            with path.open("ab") as media:
                media.write(b"written by another program")
            left_by_the_other.append(path.read_bytes())
            hold(path, sharing)
        return writes.write(raw_path, repairs)

    history, left_alone = [], {}
    _changed, failure = _save([path, other] if beside else [path], write, workers=1, history=history,
                              left_alone=left_alone)

    assert (failure["edit_outcome"], failure["failure_stage"]) == ("failed_rolled_back", "media_write")
    assert left_alone == {} and "unfinished_tracks" not in failure
    assert history[0]["failed_files"] == [{"name": "01.mp3", "reason": "the file could not be written"}]
    assert _title(other) == "Old"
