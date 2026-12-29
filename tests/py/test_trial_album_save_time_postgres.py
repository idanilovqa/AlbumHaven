"""Trial only, never merged: what reading each file's own tags before a save costs a save of a whole album.

30 MP3 files of about 6 MB, once with a 1 MB picture each and once without, the app's save route, a real database.
The saves alternate between the app as it is ("with") and as it was before the change ("without": no read before the
save, and the check after it loads the picture), in one process and so on one processor. The rule, written before
this run, over 60 pairs after two that do not count, difference = with - without the read:
slower: at least 40 pairs slower and their median at least +10 ms. No slowdown found: the median within 10 ms and
fewer than 40 pairs slower. Everything else: not decided.
"""
from __future__ import annotations

import statistics
import time
from pathlib import Path

import pytest

from tests.py import test_edits_always_save_rows_postgres as rows
from tests.py.test_edits_always_save_rows_postgres import _post_edit, edit_route  # noqa: F401 (live fixture)
from tests.py.test_queued_tag_save_of_renamed_songs_postgres import _publish

pytestmark = pytest.mark.real_media_write_reservations

FILES, PAIRS = 30, 60


@pytest.fixture(params=[1_000_000, 0], ids=["with pictures", "without pictures"])
def album(request, monkeypatch):
    write = rows._write_mp3
    monkeypatch.setattr(rows, "TITLES", tuple(f"Song {number:02}" for number in range(1, FILES + 1)))

    def write_whole_song(base_audio, path, *, title, number):
        from mutagen.id3 import APIC, ID3

        longer = base_audio.with_name("whole-song.mp3")
        if not longer.exists():
            sound = base_audio.read_bytes()
            longer.write_bytes(sound * (6_000_000 // len(sound)))
        entry = write(longer, path, title=title, number=number)
        if request.param:
            tags = ID3(path)
            tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="", data=bytes(request.param)))
            tags.save(path)
        stat = Path(path).stat()
        return {**entry, "mtime": stat.st_mtime, "size": stat.st_size}

    monkeypatch.setattr(rows, "_write_mp3", write_whole_song)
    return request.getfixturevalue("edit_route")


def test_trial_a_save_of_a_whole_album_with_and_without_the_read(album, monkeypatch):
    from music_app.services import edit_workflows, metadata
    from music_app.services.held_tags import HeldTags
    from music_app.services.save_tasks import save_task_result

    paths = list(album.entries)
    _publish(album, *paths)
    read, reads, checks = edit_workflows.read_held_tags, [], []

    def timed(held_tags, times):
        def run(*args):
            began = time.perf_counter()
            try:
                return held_tags(*args)
            finally:
                times.append((time.perf_counter() - began) * 1000)
        return run

    def no_read(jobs, _workers, meanwhile):
        meanwhile()
        return edit_workflows.HeldTagsByPath({path: HeldTags({}, dict(repairs)) for path, _entry, repairs in jobs})

    read_back = metadata.open_written_tags

    def save(number, reading):
        monkeypatch.setattr(
            metadata, "open_written_tags", read_back if reading else lambda path, _as_written: metadata.open_tag_file(path, easy=True))
        monkeypatch.setattr(edit_workflows, "read_held_tags", timed(read, reads) if reading else timed(no_read, checks))
        began = time.perf_counter()
        status, payload, _elapsed = _post_edit(album, {path: {"genre": f"Genre {number}"} for path in paths})
        assert status == 200 and payload.get("ok") is True, (status, payload)
        while (task := save_task_result(payload["save_task_id"]))["status"] not in ("completed", "failed"):
            time.sleep(0.005)
        assert task["status"] == "completed", task
        return (time.perf_counter() - began) * 1000

    pairs = []
    for pair in range(PAIRS + 2):
        order = (True, False) if pair % 2 else (False, True)
        pairs.append({reading: save(2 * pair + place, reading) for place, reading in enumerate(order)})
    pairs = pairs[2:]
    differences = [pair[True] - pair[False] for pair in pairs]
    middle, slower = statistics.median(differences), sum(value > 0 for value in differences)
    verdict = (
        "slower" if slower >= 40 and middle >= 10
        else "no slowdown found" if abs(middle) <= 10 and slower < 40 else "not decided")
    for name, reading in (("with", True), ("without", False)):
        times = sorted(pair[reading] for pair in pairs)
        print(f"[album-save] {name} the read: median {statistics.median(times):.0f} ms, slowest {[round(t) for t in times[-5:]]}, all {[round(t) for t in times]}")
    print(f"[album-save] differences {[round(value) for value in differences]} median {middle:+.1f} ms, "
          f"{slower} of {PAIRS} slower: {verdict}")
    for name, times in (("the read beside the checks", reads[2:]), ("the checks alone", checks[2:])):
        print(f"[album-save] {name}: median {statistics.median(times):.1f} ms, all {[round(value) for value in times]}")
    pytest.fail(f"trial: shows its numbers; {verdict}")
