"""Trial only, never merged: what reading each file's own tags before a save costs a save of a whole album.

MP3 files of about 6 MB: 30 with a 1 MB picture each, 30 without, and 5 without, the size of the consecutive saves.
The app's save route, a real database. The saves alternate between the app as it is ("with") and as it was before the
change ("without": no read before the save, and the check after it loads the picture), in one process and so on one
processor; which goes first swaps from pair to pair. The read before the save has its own timer in both versions.
The rule, written before this run, reads three runs of 60 pairs each, difference = with - without the read, M = the
median of the three medians:
30 songs without pictures, about 12 ms more are agreed: more than agreed: M above +15 ms. As agreed: M at most +15 ms
and no run's median above +20 ms. Everything else: not decided.
30 songs with pictures: slower: M at least +10 ms and at least 40 of 60 pairs slower in two of the three runs. Not
slower: M at most +10 ms and no run's median above +20 ms. Everything else: not decided.
5 songs without pictures: slower: M above +10 ms and at least 40 of 60 pairs slower in two of the three runs. Not
slower: M at most +10 ms and no run's median above +20 ms. Everything else: not decided.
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

PAIRS = 60


@pytest.fixture(
    params=[(30, 1_000_000), (30, 0), (5, 0)],
    ids=["30 with pictures", "30 without pictures", "5 without pictures"])
def album(request, monkeypatch):
    files, picture_bytes = request.param
    write = rows._write_mp3
    monkeypatch.setattr(rows, "TITLES", tuple(f"Song {number:02}" for number in range(1, files + 1)))

    def write_whole_song(base_audio, path, *, title, number):
        from mutagen.id3 import APIC, ID3

        longer = base_audio.with_name("whole-song.mp3")
        if not longer.exists():
            sound = base_audio.read_bytes()
            longer.write_bytes(sound * (6_000_000 // len(sound)))
        entry = write(longer, path, title=title, number=number)
        if picture_bytes:
            tags = ID3(path)
            tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="", data=bytes(picture_bytes)))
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
    read, reads = edit_workflows.read_held_tags, []

    def no_read(jobs, _workers):
        return edit_workflows.HeldTagsByPath({path: HeldTags({}, dict(repairs)) for path, _entry, repairs in jobs})

    def timed(reader):
        def read_and_note(jobs, workers):
            began = time.perf_counter()
            try:
                return reader(jobs, workers)
            finally:
                reads.append((time.perf_counter() - began) * 1000)
        return read_and_note

    read_back = metadata.open_written_tags

    def save(number, reading):
        monkeypatch.setattr(
            metadata, "open_written_tags", read_back if reading else lambda path, _written: metadata.open_tag_file(path, easy=True))
        monkeypatch.setattr(edit_workflows, "read_held_tags", timed(read if reading else no_read))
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
        times = {}
        for place, reading in enumerate(order):
            times[reading] = save(2 * pair + place, reading)
            assert len(reads) == 2 * pair + place + 1, "each save reads once"
            times[reading, "read"] = reads[-1]
        pairs.append(times)
    pairs = pairs[2:]
    differences = [pair[True] - pair[False] for pair in pairs]
    middle, slower = statistics.median(differences), sum(value > 0 for value in differences)
    for name, reading in (("with", True), ("without", False)):
        times = sorted(pair[reading] for pair in pairs)
        print(f"[album-save] {name} the read: median {statistics.median(times):.0f} ms, slowest {[round(t) for t in times[-5:]]}, all {[round(t) for t in times]}")
    print(f"[album-save] differences {[round(value) for value in differences]} median {middle:+.1f} ms, "
          f"{slower} of {PAIRS} slower")
    for name, reading in (("with", True), ("without", False)):
        taken = [pair[reading, "read"] for pair in pairs]
        print(f"[album-save] {name}: the read's own time: median {statistics.median(taken):.2f} ms, "
              f"slowest {sorted(round(value, 1) for value in taken)[-5:]}")
    pytest.fail("trial: shows its numbers")
