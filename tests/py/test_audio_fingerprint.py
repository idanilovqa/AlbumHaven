"""A song's acoustic fingerprint, on sound generated here."""
from __future__ import annotations

import math
import random
import subprocess
from array import array
from types import SimpleNamespace

import pytest

from music_app.services import audio_fingerprint as sound

RATE = sound.SAMPLE_RATE


def _numbers(fingerprint: bytes) -> list[int]:
    return [int.from_bytes(fingerprint[place:place + 4], "little") for place in range(0, len(fingerprint), 4)]


def _made_up(seed: int, count: int = 400) -> bytes:
    """A fingerprint of no real song."""
    return random.Random(seed).randbytes(4 * count)


def _with_flips(fingerprint: bytes, part: float) -> bytes:
    """The fingerprint with this part of its bits turned."""
    bits = 8 * len(fingerprint)
    turned = sum(1 << place for place in random.Random(1).sample(range(bits), round(bits * part)))
    return (int.from_bytes(fingerprint, "little") ^ turned).to_bytes(len(fingerprint), "little")


def test_the_numbers_are_chromaprints():
    samples = array("h", (int(3000 * math.sin(2 * math.pi * (200 + 40 * (i // RATE % 7)) * i / RATE)
                              + 2000 * math.sin(2 * math.pi * (500 + 60 * (i // (2 * RATE) % 5)) * i / RATE))
                          for i in range(8 * RATE)))
    # Every fifth number of what ffmpeg's own Chromaprint (`-f chromaprint -fp_format raw`) says of this sound.
    assert _numbers(sound.fingerprint_samples(samples))[:40:5] == [
        89256378, 1101112618, 2443295542, 3039664756, 3056417380, 3333304412, 1089336409, 275560794]


def test_a_sound_too_short_has_no_fingerprint():
    assert sound.fingerprint_samples(array("h", [0] * RATE)) == b""


def test_likeness_lines_two_fingerprints_up():
    song = _made_up(1)
    silence = sound._SILENT_NUMBER.to_bytes(4, "little") * 300
    assert sound.likeness(song, song) == 1.0
    assert sound.likeness(silence + song, song + silence) == 1.0
    assert sound.likeness(_made_up(2, 200) + song, song) == 1.0
    assert sound.likeness(song, _made_up(2)) < 0.6


@pytest.mark.parametrize("turned, same", [(0.05, True), (0.11, None), (0.17, False), (0.5, False)])
def test_only_a_clear_likeness_decides(turned, same):
    song = _made_up(1)
    assert sound.same_recording(song, _with_flips(song, turned)) is same


def test_a_transfer_that_runs_faster_is_the_same_recording_and_one_without_its_singer_is_not():
    song = _made_up(1, 900)
    # One number is missing half way: as one piece the songs drift apart, section by section they agree.
    faster = song[:4 * 480] + song[4 * 481:]
    assert sound.likeness(song, faster) < sound.SAME_RECORDING_LIKENESS
    assert sound.same_recording(song, faster) is True
    # The same playing, with something else on top in a third of it.
    other = song[:4 * 480] + _with_flips(song[4 * 480:4 * 780], 0.25) + song[4 * 780:]
    assert sound.OTHER_RECORDING_LIKENESS < sound.likeness(song, other) < sound.SAME_RECORDING_LIKENESS
    assert sound.same_recording(song, other) is None


@pytest.mark.parametrize("other", [b"", _made_up(1, 100), bytes(4 * 400), sound._SILENT_NUMBER.to_bytes(4, "little") * 400])
def test_too_little_sound_decides_nothing(other):
    # None, a few seconds, one steady hum and silence.
    assert sound.same_recording(other, other) is None
    assert sound.same_recording(_made_up(1), other) is None


@pytest.mark.parametrize("built_with_chromaprint", [True, False])
def test_a_file_is_decoded_by_whichever_ffmpeg_there_is(monkeypatch, built_with_chromaprint):
    commands = []

    def run(command, **_options):
        commands.append(command)
        if "-muxers" in command:
            return SimpleNamespace(stdout="  E  chromaprint     Chromaprint\n" if built_with_chromaprint else "")
        return SimpleNamespace(returncode=0, stdout=b"\1\2\3\4" * RATE)

    monkeypatch.setattr(sound.subprocess, "run", run)
    monkeypatch.setattr(sound, "fingerprint_samples", lambda samples, _checkpoint: ("computed", len(samples)))
    sound._has_chromaprint.cache_clear()
    found = sound.fingerprint_file("song.flac", "some-ffmpeg")
    sound._has_chromaprint.cache_clear()
    assert found == (b"\1\2\3\4" * RATE if built_with_chromaprint else ("computed", 2 * RATE))
    assert ("chromaprint" in commands[-1]) is built_with_chromaprint


@pytest.mark.parametrize("outcome", ["refused", "nothing", "too long"])
def test_a_file_that_cannot_be_decoded_says_so_without_its_path(monkeypatch, outcome):
    def run(_command, **_options):
        if outcome == "too long":
            raise subprocess.TimeoutExpired("ffmpeg private.flac", 1)
        return SimpleNamespace(returncode=int(outcome == "refused"), stdout=b"", stderr=b"private.flac: broken")

    monkeypatch.setattr(sound, "_has_chromaprint", lambda _executable: True)
    monkeypatch.setattr(sound.subprocess, "run", run)
    with pytest.raises(sound.FingerprintUnavailable) as failure:
        sound.fingerprint_file("private.flac", "some-ffmpeg")
    assert "private" not in str(failure.value)
