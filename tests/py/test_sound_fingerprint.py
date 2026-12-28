"""The fingerprint of a song: which part of its file is read, and what an FFmpeg without the muxer or a file without
sound ends as. The sounds are made here."""
from __future__ import annotations

import math
import shutil
import struct
import subprocess
import wave

import pytest

from music_app.services import sound_fingerprint
from music_app.services.sound_fingerprint import fingerprint, makes_fingerprints

RATE = 8000


def _tune(path, *melodies, seconds=12):
    """One file of melodies one after another, each a row of notes of its own."""
    frames = bytearray()
    for melody in melodies:
        for index in range(RATE * seconds):
            note = (index // (RATE // 4) * melody) % 24
            frames += struct.pack("<h", int(9000 * math.sin(2 * math.pi * 220 * 2 ** (note / 12) * index / RATE)))
    with wave.open(str(path), "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(RATE)
        file.writeframes(bytes(frames))
    return path


@pytest.fixture(autouse=True)
def _asked_anew():
    makes_fingerprints.cache_clear()
    yield
    makes_fingerprints.cache_clear()


@pytest.fixture
def ffmpeg():
    found = shutil.which("ffmpeg")
    if not found or not makes_fingerprints(found):
        pytest.skip("this FFmpeg has no chromaprint muxer")
    return found


@pytest.fixture
def ran(monkeypatch):
    """FFmpeg faked: what it is asked, and what it answers."""
    class Ran(list):
        answer = (0, b"")

    ran = Ran()

    def run(command, **_options):
        ran.append(command[command.index("ffmpeg"):])
        return subprocess.CompletedProcess(command, ran.answer[0], ran.answer[1], b"")

    monkeypatch.setattr(sound_fingerprint.subprocess, "run", run)
    return ran


def test_a_song_of_a_cue_sheet_sounds_as_its_own_file_and_not_as_its_neighbour(tmp_path, ffmpeg):
    image = _tune(tmp_path / "image.wav", 5, 7)
    second = fingerprint(_tune(tmp_path / "second.wav", 7), ffmpeg_executable=ffmpeg)
    assert second
    assert fingerprint(image, ffmpeg_executable=ffmpeg, start_seconds=12, length_seconds=12) == second
    assert fingerprint(image, ffmpeg_executable=ffmpeg, length_seconds=12) != second


def test_a_song_too_short_has_none_and_a_file_without_sound_says_so_without_its_name(tmp_path, ffmpeg):
    assert fingerprint(_tune(tmp_path / "short.wav", 5, seconds=1), ffmpeg_executable=ffmpeg) is None
    damaged = tmp_path / "Saltwind.flac"
    damaged.write_bytes(b"no sound here")
    with pytest.raises(RuntimeError) as error:
        fingerprint(damaged, ffmpeg_executable=ffmpeg)
    assert str(error.value) == sound_fingerprint.NOT_READ


@pytest.mark.parametrize("start, length, read", [
    (0, None, ["-t", "120.000000"]),
    (0, 95.5, ["-t", "95.500000"]),
    (3600.04, 400, ["-ss", "3600.040000", "-t", "120.000000"]),
])
def test_two_minutes_at_most_are_read_from_the_songs_own_start(tmp_path, ran, start, length, read):
    ran.answer = (0, b"AQAAAQAAAAA\n")
    assert fingerprint(tmp_path / "Saltwind.flac", ffmpeg_executable="ffmpeg", start_seconds=start,
                       length_seconds=length) == "AQAAAQAAAAA"
    [command] = ran
    assert command[command.index("1") + 1:command.index("-i")] == read


def test_a_song_without_a_length_starts_nothing(tmp_path, ran):
    assert fingerprint(tmp_path / "Saltwind.flac", ffmpeg_executable="ffmpeg", length_seconds=0) is None
    assert ran == []


@pytest.mark.parametrize("told, makes", [
    (b"Muxer chromaprint [Chromaprint]:\n", True), (b"Unknown format 'chromaprint'.\n", False)])
def test_an_ffmpeg_is_asked_once_whether_it_makes_fingerprints(ran, told, makes):
    ran.answer = (0, told)
    assert [makes_fingerprints("ffmpeg"), makes_fingerprints("ffmpeg")] == [makes, makes]
    assert len(ran) == 1


def test_on_an_ffmpeg_without_the_muxer_the_lane_looks_nothing_up_and_a_song_asked_anyway_is_not_read(
        tmp_path, monkeypatch, caplog):
    """No fake: the FFmpeg the app carries is really asked. Where a release of it has the muxer, the lane looks up."""
    import imageio_ffmpeg

    from music_app.services import ffmpeg_runtime
    from music_app.services.sound_lookups import build_sound_lookup_worker

    carried = imageio_ffmpeg.get_ffmpeg_exe()
    makes = makes_fingerprints(carried)
    monkeypatch.setattr(ffmpeg_runtime, "resolve_ffmpeg_executable", lambda: carried)
    caplog.set_level("INFO", logger="music_app.services.sound_lookups")
    worker = build_sound_lookup_worker(config={"ACOUSTID_APP_KEY": "made-up", "ACOUSTID_USER_KEY": "made-up"})

    assert (worker._processor._client is None) == (not makes)
    said = [record.getMessage() for record in caplog.records]
    assert said == ([] if makes else ["Songs are not looked up by sound: this FFmpeg makes no fingerprints."])
    assert carried not in " ".join(said)
    if makes:
        assert fingerprint(_tune(tmp_path / "tune.wav", 5), ffmpeg_executable=carried)
    else:
        # Asked all the same, it ends as a file without readable sound: no crash, and no path in what it says.
        with pytest.raises(RuntimeError) as error:
            fingerprint(_tune(tmp_path / "tune.wav", 5), ffmpeg_executable=carried)
        assert str(error.value) == sound_fingerprint.NOT_READ
