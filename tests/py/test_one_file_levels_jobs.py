"""The measuring lane's step, with its queue and store faked: what each job's file ends as."""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

from music_app.services.one_file_gaps import Levels
from music_app.services.one_file_levels_jobs import OneFileLevelsProcessor

NOW = datetime(2026, 12, 22, 18, 0, tzinfo=timezone.utc)


class _Jobs:
    def __init__(self, found):
        self.found, self.finished = found, []

    def claim_due_job(self, **_kwargs):
        return {"id": 7} if self.found is not False else None

    def load(self, *, job_id, worker_id):
        return self.found

    def finish(self, **finished):
        self.finished.append({key: finished[key] for key in ("job_id", "state", "classification", "retry_at",
                                                              "safe_error")})
        return True


class _Store:
    def __init__(self):
        self.stored, self.problems = [], []

    def put(self, path, levels, measured):
        if os.stat(path).st_mtime_ns != measured["modified_at_ns"]:
            return False
        self.stored.append((path.name, levels))
        return True

    def put_problem(self, path, problem, measured):
        if os.stat(path).st_mtime_ns != measured["modified_at_ns"]:
            return False
        self.problems.append((path.name, problem))
        return True


def _step(found, measure, on_measured=None):
    jobs, store = _Jobs(found), _Store()
    handed_on = []

    def hand_on(album_key):
        # The job is finished before the album is handed on.
        handed_on.append((album_key, [row["state"] for row in jobs.finished]))
        if on_measured is not None:
            on_measured(album_key)

    result = OneFileLevelsProcessor(jobs=jobs, store=store, ffmpeg_executable="ffmpeg", measure=measure,
                                    on_measured=hand_on, now=lambda: NOW).process_next(worker_id="one-file-levels-test")
    store.handed_on = handed_on
    return result, jobs.finished, store


def _never(*_args, **_kwargs):
    raise AssertionError("nothing is decoded")


def test_nothing_waiting_is_no_step():
    assert _step(False, _never)[0] == {"processed": False}


def test_a_file_that_is_gone_or_no_longer_one_file_ends_quietly(tmp_path):
    present = tmp_path / "Saltwind.flac"
    present.write_bytes(b"audio")
    for found in (None, {"private_path": str(tmp_path / "gone.flac"), "album_key": "gone", "one_file": True},
                  {"private_path": str(present), "album_key": "saltwind", "one_file": False}):
        result, finished, store = _step(found, _never)
        assert result == {"processed": True, "state": "succeeded", "classification": "nothing_to_measure"}
        assert [(row["state"], row["safe_error"]) for row in finished] == [("succeeded", None)]
        assert (store.stored, store.problems, store.handed_on) == ([], [], [])


def test_a_measured_file_stores_its_levels_and_its_job_succeeds(tmp_path):
    path = tmp_path / "Saltwind.flac"
    path.write_bytes(b"audio")
    levels = Levels(b"\x00\x10")

    result, finished, store = _step({"private_path": str(path), "album_key": "saltwind", "one_file": True}, lambda *_a, **_k: levels)

    assert result["classification"] == "measured"
    assert store.stored == [("Saltwind.flac", levels)]
    assert [(row["state"], row["classification"]) for row in finished] == [("succeeded", "measured")]
    assert store.handed_on == [("saltwind", ["succeeded"])], "handed on by its key once its job is done"


def test_a_hand_on_that_fails_leaves_the_measured_file_measured(tmp_path):
    path = tmp_path / "Saltwind.flac"
    path.write_bytes(b"audio")

    def failing(_album_key):
        raise ConnectionError("down")

    result, finished, store = _step({"private_path": str(path), "album_key": "saltwind", "one_file": True},
                                    lambda *_a, **_k: Levels(b"\x10"), failing)

    assert result["classification"] == "measured"
    assert [row["state"] for row in finished] == ["succeeded"]


def test_a_file_that_cannot_be_decoded_keeps_its_reason_and_is_not_tried_again(tmp_path):
    path = tmp_path / "Saltwind.flac"
    path.write_bytes(b"not audio")

    def broken(*_args, **_kwargs):
        raise RuntimeError("The file could not be decoded: Invalid data found when processing input")

    result, finished, store = _step({"private_path": str(path), "album_key": "saltwind", "one_file": True}, broken)

    reason = "The file could not be decoded: Invalid data found when processing input"
    assert store.problems == [("Saltwind.flac", reason)]
    assert finished == [{"job_id": 7, "state": "exhausted", "classification": "not_decoded", "retry_at": None,
                         "safe_error": reason}]
    assert result["state"] == "exhausted"
    assert store.handed_on == [], "nothing measured to hand on"


def test_a_file_changed_during_its_decode_stores_nothing_and_is_measured_again_a_minute_later(tmp_path):
    path = tmp_path / "Saltwind.flac"
    path.write_bytes(b"audio")

    def changing(file, **_kwargs):
        stat = file.stat()
        os.utime(file, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
        return Levels(b"\x05")

    result, finished, store = _step({"private_path": str(path), "album_key": "saltwind", "one_file": True}, changing)

    assert store.stored == []
    # A file still being copied is not decoded again and again: it waits a minute.
    assert finished == [{"job_id": 7, "state": "retry_wait", "classification": "file_changed",
                         "retry_at": NOW + timedelta(minutes=1), "safe_error": None}]
    assert result["state"] == "retry_wait"


def test_a_file_whose_library_root_is_offline_waits_for_its_drive_and_is_never_ended(tmp_path):
    offline = tmp_path / "unmounted"
    found = {"private_path": str(offline / "Saltwind.flac"), "root_path": str(offline), "album_key": "saltwind",
             "one_file": True}

    result, finished, store = _step(found, _never)

    assert finished == [{"job_id": 7, "state": "retry_wait", "classification": "library_offline",
                         "retry_at": NOW + timedelta(minutes=5), "safe_error": None}]
    assert (result["state"], store.stored, store.problems, store.handed_on) == ("retry_wait", [], [], [])


def test_a_drive_that_goes_away_while_the_file_is_read_waits_for_it_too(tmp_path, monkeypatch):
    from music_app.services import one_file_levels_jobs

    root = tmp_path / "drive"
    root.mkdir()
    path = root / "Saltwind.flac"
    path.write_bytes(b"audio")

    def gone(_path):
        # The drive goes between the file's check and its size and time.
        root_alive.append(False)
        raise OSError("The device is not ready")

    root_alive = []
    monkeypatch.setattr(one_file_levels_jobs, "file_identity", gone)
    monkeypatch.setattr(one_file_levels_jobs, "_readable", lambda _root: not root_alive)

    result, finished, _store = _step({"private_path": str(path), "root_path": str(root), "album_key": "saltwind",
                                      "one_file": True}, _never)

    assert [(row["state"], row["classification"], row["retry_at"]) for row in finished] == [
        ("retry_wait", "library_offline", NOW + timedelta(minutes=5))]
    assert result["state"] == "retry_wait"


def test_a_file_gone_from_a_readable_library_root_ends_quietly(tmp_path):
    result, finished, _store = _step({"private_path": str(tmp_path / "gone.flac"), "root_path": str(tmp_path),
                                      "album_key": "gone", "one_file": True}, _never)

    assert (result["classification"], [row["state"] for row in finished]) == ("nothing_to_measure", ["succeeded"])


def test_the_measuring_count_shows_only_while_a_lane_can_measure():
    from music_app.services import one_file_levels_jobs
    from music_app.services.musicbrainz_corrections import _measuring_progress

    waiting = {"measuring_checked": 0, "measuring_total": 3}
    assert _measuring_progress(waiting) is None, "no lane (no FFmpeg, or the worker off): no endless 0 of 3"
    lane = object()
    one_file_levels_jobs._LANES.add(lane)
    try:
        assert _measuring_progress(waiting) == {"checked": 0, "total": 3}
    finally:
        one_file_levels_jobs._LANES.discard(lane)
