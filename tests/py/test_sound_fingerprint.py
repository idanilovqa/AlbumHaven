"""The fingerprint of a song: which part of its file is read, what makes it (the carried fpcalc), and what a file
without sound, or a computer without the program, ends as. The sounds are made here."""
from __future__ import annotations

import hashlib
import math
import struct
import subprocess
import wave

import pytest

from music_app.services import sound_fingerprint
from music_app.services.sound_fingerprint import carried_fpcalc, fingerprint

RATE = 8000
# What the carried fpcalc makes of _tune(5): the same text on every computer it runs on.
TUNE_5 = "AQAAS2SaKHESIWGU5oizB08e4RmPPTnYMDlOwQmTQ72OR1PxP4kwJj6uDGGOZD_-IReSH9YZ3Jk1nB-ehMdwHVTmBApzpcMf4hjzSLFwDtyWo1aOME1Z6AljIfeWYsU_5Eh47MlDBbch_Yf1RMpE3M_wfMETljh2IaWPxD9-BX-KPTp-0BQqLkeyJMuRJ3g2JsQafviOfBDfI88ZPKeQ_AiTHJXM4zmeujh2geFzhEmSHuKQYMAhRKwRFABCGWBCEbQEI4ggxBhQyAEoEWSSWAUQMkAAYohR7iiAFHECEqgolExJRgAgBiklGIBOOQOQAQ"


def _tune(path, *melodies, seconds=12, rate=RATE):
    """One file of melodies one after another, each a row of notes of its own."""
    frames = bytearray()
    for melody in melodies:
        for index in range(rate * seconds):
            note = (index // (rate // 4) * melody) % 24
            frames += struct.pack("<h", int(9000 * math.sin(2 * math.pi * 220 * 2 ** (note / 12) * index / rate)))
    with wave.open(str(path), "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(rate)
        file.writeframes(bytes(frames))
    return path


@pytest.fixture(autouse=True)
def _asked_anew():
    carried_fpcalc.cache_clear()
    yield
    carried_fpcalc.cache_clear()


@pytest.fixture
def no_fpcalc(monkeypatch):
    """A computer no fpcalc is carried for."""
    monkeypatch.setattr(sound_fingerprint, "_FPCALC_FOR", {})


@pytest.fixture
def carried():
    """The carried fpcalc and the app's own FFmpeg, where a program is carried for this computer."""
    import imageio_ffmpeg

    fpcalc = carried_fpcalc()
    if not fpcalc:
        pytest.skip("no fpcalc is carried for this computer")
    return fpcalc, imageio_ffmpeg.get_ffmpeg_exe()


def _fpcalc_on_the_file(fpcalc, path):
    made = subprocess.run([fpcalc, "-length", "120", "-plain", str(path)], capture_output=True, check=True, timeout=120)
    return made.stdout.decode("ascii").strip()


@pytest.fixture
def ran(monkeypatch):
    """The two programs faked: what FFmpeg is asked."""
    ran = []

    def run(decode, _flags, _fpcalc):
        ran.append(decode[decode.index("ffmpeg"):])
        return "AQAAAQAAAAA"

    monkeypatch.setattr(sound_fingerprint, "carried_fpcalc", lambda: "fpcalc")
    monkeypatch.setattr(sound_fingerprint, "_through_fpcalc", run)
    return ran


@pytest.mark.parametrize("start, length, read", [
    (0, None, ["-t", "120.000000"]),
    (0, 95.5, ["-t", "95.500000"]),
    (3600.04, 400, ["-ss", "3600.040000", "-t", "120.000000"]),
])
def test_two_minutes_at_most_are_read_from_the_songs_own_start(tmp_path, ran, start, length, read):
    assert fingerprint(tmp_path / "Saltwind.flac", ffmpeg_executable="ffmpeg", start_seconds=start,
                       length_seconds=length) == "AQAAAQAAAAA"
    [command] = ran
    assert command[command.index("1") + 1:command.index("-i")] == read


def test_a_song_without_a_length_starts_nothing(tmp_path, ran):
    assert fingerprint(tmp_path / "Saltwind.flac", ffmpeg_executable="ffmpeg", length_seconds=0) is None
    assert ran == []


def test_where_no_program_is_carried_the_lane_looks_nothing_up_and_a_song_asked_anyway_is_not_read(
        tmp_path, monkeypatch, caplog, no_fpcalc):
    import imageio_ffmpeg

    from music_app.services import ffmpeg_runtime
    from music_app.services.sound_lookups import build_sound_lookup_worker

    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    monkeypatch.setattr(ffmpeg_runtime, "resolve_ffmpeg_executable", lambda: ffmpeg)
    caplog.set_level("INFO", logger="music_app.services.sound_lookups")
    worker = build_sound_lookup_worker(config={"ACOUSTID_APP_KEY": "made-up", "ACOUSTID_USER_KEY": "made-up"})

    assert worker._processor._client is None
    assert [record.getMessage() for record in caplog.records] == [
        "Songs are not looked up by sound: this computer has no FFmpeg, or no fingerprint program is carried for it."]
    with pytest.raises(RuntimeError) as error:
        fingerprint(_tune(tmp_path / "tune.wav", 5), ffmpeg_executable=ffmpeg)
    assert str(error.value) == sound_fingerprint.NOT_READ


def test_the_carried_programs_are_the_pinned_ones_and_the_notice_names_them():
    folder = sound_fingerprint._CARRIED
    notice = (folder / "NOTICE.md").read_text(encoding="utf-8")
    for name, pinned in sound_fingerprint.FPCALC_SHA256.items():
        assert hashlib.sha256((folder / name).read_bytes()).hexdigest() == pinned
        assert f"`{name}` | `{pinned}`" in notice
    assert sound_fingerprint._FPCALC_FOR == {
        ("win32", "amd64"): "windows-x86_64/fpcalc.exe", ("linux", "x86_64"): "linux-x86_64/fpcalc"}
    assert set(sound_fingerprint._FPCALC_FOR.values()) == set(sound_fingerprint.FPCALC_SHA256)
    assert {file.name for file in folder.iterdir()} == {
        "NOTICE.md", "LICENSE-MIT.txt", "LICENSE-LGPL-2.1.txt", "windows-x86_64", "linux-x86_64"}


@pytest.mark.parametrize("wrong", ["another file", "not a program"])
def test_a_program_that_is_not_the_pinned_one_or_may_not_be_run_is_not_run(monkeypatch, carried, wrong):
    name = sound_fingerprint._FPCALC_FOR[(sound_fingerprint.sys.platform, sound_fingerprint.platform.machine().casefold())]
    carried_fpcalc.cache_clear()
    if wrong == "another file":
        monkeypatch.setitem(sound_fingerprint.FPCALC_SHA256, name, "0" * 64)
    else:
        monkeypatch.setattr(sound_fingerprint.os, "access", lambda _path, _mode: False)
    assert carried_fpcalc() is None


def test_the_carried_fpcalc_makes_of_the_piped_sound_what_it_makes_of_the_file(tmp_path, carried):
    fpcalc, ffmpeg = carried
    tune = _tune(tmp_path / "tune.wav", 5)
    assert fingerprint(tune, ffmpeg_executable=ffmpeg) == _fpcalc_on_the_file(fpcalc, tune) == TUNE_5
    # A song at 96,000 Hz reaches fpcalc at that rate.
    fine = _tune(tmp_path / "fine.wav", 7, seconds=6, rate=96000)
    assert fingerprint(fine, ffmpeg_executable=ffmpeg) == _fpcalc_on_the_file(fpcalc, fine)


def test_with_the_carried_fpcalc_a_song_cut_from_inside_a_file_sounds_as_that_song_alone(tmp_path, carried):
    fpcalc, ffmpeg = carried
    image = _tune(tmp_path / "image.wav", 5, 7)
    second = _tune(tmp_path / "second.wav", 7)
    cut = fingerprint(image, ffmpeg_executable=ffmpeg, start_seconds=12, length_seconds=12)
    assert cut == _fpcalc_on_the_file(fpcalc, second) == fingerprint(second, ffmpeg_executable=ffmpeg)
    assert fingerprint(image, ffmpeg_executable=ffmpeg, length_seconds=12) == TUNE_5 != cut


def test_with_the_carried_fpcalc_a_song_of_a_cd_image_has_a_fingerprint(tmp_path, carried):
    from tests.py.lossless_formats_testing import ImageTrack, write_cd_image

    _fpcalc, ffmpeg = carried
    image = write_cd_image(tmp_path / "Saltwind" / "Amberline", "Amberline", [ImageTrack(75 * 8), ImageTrack(75 * 8)])
    whole = fingerprint(image, ffmpeg_executable=ffmpeg)
    assert whole and fingerprint(image, ffmpeg_executable=ffmpeg, start_seconds=8, length_seconds=8)


def test_with_the_carried_fpcalc_a_short_song_has_none_and_a_file_without_sound_says_so_without_its_name(
        tmp_path, carried):
    _fpcalc, ffmpeg = carried
    assert fingerprint(_tune(tmp_path / "short.wav", 5, seconds=1), ffmpeg_executable=ffmpeg) is None
    assert fingerprint(_tune(tmp_path / "tune.wav", 5), ffmpeg_executable=ffmpeg, start_seconds=40) is None
    damaged = tmp_path / "Saltwind.flac"
    damaged.write_bytes(b"no sound here")
    with pytest.raises(RuntimeError) as error:
        fingerprint(damaged, ffmpeg_executable=ffmpeg)
    assert str(error.value) == sound_fingerprint.NOT_READ


def test_both_programs_are_ended_when_the_time_is_up(tmp_path, carried, monkeypatch):
    _fpcalc, ffmpeg = carried
    started = []
    popen = subprocess.Popen

    def watched(*arguments, **options):
        process = popen(*arguments, **options)
        started.append(process)
        return process

    monkeypatch.setattr(sound_fingerprint.subprocess, "Popen", watched)
    monkeypatch.setattr(sound_fingerprint, "_TIMEOUT_SECONDS", 0)
    with pytest.raises(RuntimeError) as error:
        fingerprint(_tune(tmp_path / "long.wav", 5, 7, 5, 7, seconds=30), ffmpeg_executable=ffmpeg)
    assert str(error.value) == sound_fingerprint.NOT_READ
    assert len(started) == 2 and all(process.poll() is not None for process in started)
