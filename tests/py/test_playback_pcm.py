from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
import struct
import subprocess
import wave

import pytest

from music_app.services import mp3_stream_map
from music_app.services.ffmpeg_runtime import resolve_ffmpeg_executable
from music_app.services.playback_encoded import _open_transcoded, open_encoded_stream
from tests.py.encoded_playback_testing import client_samples, read_stream
from music_app.services.playback_pcm import (
    PcmOpenCommand,
    SampleRateMismatch,
    pack_encoded_frame,
    read_native_sample_rate,
)


SAMPLE_RATE = 48_000


@pytest.fixture(autouse=True)
def fixture_native_sample_rate(request, monkeypatch):
    if not request.function.__name__.startswith("test_native_sample_rate_"):
        monkeypatch.setattr(
            "music_app.services.playback_pcm.read_native_sample_rate",
            lambda *_args, **_kwargs: SAMPLE_RATE,
        )


def open_command(path: Path = Path("fixture.wav"), **changes) -> PcmOpenCommand:
    command = PcmOpenCommand(
        generation=7,
        stream_id=41,
        role="current",
        path=path,
        start_frame=0,
        sample_rate=SAMPLE_RATE,
        provisional_duration_seconds=60.0,
    )
    return replace(command, **changes)


class FakeProcess:
    def __init__(self, *, stdout: bytes = b"", stderr: bytes = b"", returncode: int = 0):
        self.stdout = asyncio.StreamReader()
        self.stdout.feed_data(stdout)
        self.stdout.feed_eof()
        self.stderr = asyncio.StreamReader()
        self.stderr.feed_data(stderr)
        self.stderr.feed_eof()
        self.stdin = None
        self.returncode = None
        self._exit_code = returncode
        self.wait_calls = 0
        self.terminate_calls = 0

    async def wait(self) -> int:
        self.wait_calls += 1
        self.returncode = self._exit_code
        return self._exit_code

    def terminate(self) -> None:
        self.terminate_calls += 1
        self.returncode = self._exit_code


def start_capturing(monkeypatch, make_process=FakeProcess):
    """Starts `make_process()` in place of FFmpeg, recording each start's arguments."""
    calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

    async def start(*args, **kwargs):
        calls.append((args, kwargs))
        return make_process()

    monkeypatch.setattr("music_app.services.playback_encoded.start_child_process", start)
    return calls


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"generation": -1}, "generation"),
        ({"stream_id": 0}, "stream_id"),
        ({"role": "next"}, "role"),
        ({"start_frame": -1}, "start_frame"),
        ({"sample_rate": 0}, "sample_rate"),
        ({"provisional_duration_seconds": -0.1}, "duration"),
    ],
)
def test_pcm_open_command_rejects_invalid_values(changes, message):
    with pytest.raises((TypeError, ValueError), match=message):
        open_command(**changes)


def test_pcm_open_command_requires_segment_end_after_start():
    with pytest.raises(ValueError, match="end_frame"):
        open_command(start_frame=75, end_frame=75)


def test_pcm_open_command_normalizes_path_and_is_immutable(tmp_path):
    command = open_command(tmp_path / "song.wav")
    assert isinstance(command.path, Path)
    with pytest.raises((AttributeError, TypeError)):
        command.stream_id = 99


def test_pack_encoded_frame_uses_versioned_header_and_exact_payload():
    payload = bytes(range(13))
    message = pack_encoded_frame(
        generation=7,
        stream_id=41,
        role="continuity",
        sequence=3,
        payload=payload,
    )

    assert message[:4] == b"AHPC"
    assert struct.unpack(">BBHIIII", message[4:24]) == (2, 1, 0, 7, 41, 3, len(payload))
    assert message[24:] == payload


# Owner decision (2026-12-08): raw audio is never sent, so a seek is encoded here as FLAC.
def test_encoder_builds_path_independent_accurate_seek_and_flac_stereo_command(tmp_path, monkeypatch):
    calls = start_capturing(monkeypatch)
    source = tmp_path / "music with spaces.wav"
    read_stream(_open_transcoded(
        open_command(source, start_frame=72_000, end_frame=96_000), "original", "ffmpeg-test",
    ))

    args, kwargs = calls[0]
    assert args[0] == "ffmpeg-test"
    assert args[args.index("-i") + 1] == str(source)
    assert args.index("-ss") < args.index("-i")
    assert float(args[args.index("-ss") + 1]) == pytest.approx(1.5)
    assert args[args.index("-f") + 1] == "flac"
    assert args[args.index("-c:a") + 1] == "flac"
    assert args[args.index("-ac") + 1] == "2"
    assert "-ar" not in args
    assert args[-1] == "pipe:1"
    assert "creationflags" in kwargs


def test_encoder_uses_bounded_preroll_and_residual_seek_for_encoded_input(tmp_path, monkeypatch):
    calls = start_capturing(monkeypatch)
    source = tmp_path / "encoded.mp3"
    read_stream(_open_transcoded(
        open_command(source, start_frame=72_000, end_frame=96_000), "original", "ffmpeg-test",
    ))

    args, _kwargs = calls[0]
    input_index = args.index("-i")
    seek_indexes = [index for index, value in enumerate(args) if value == "-ss"]
    assert len(seek_indexes) == 2
    input_seek_index, residual_seek_index = seek_indexes
    input_seek_seconds = float(args[input_seek_index + 1])
    residual_seek_seconds = float(args[residual_seek_index + 1])
    assert input_seek_index < input_index < residual_seek_index
    assert input_seek_seconds == pytest.approx(1.5 - 0.25)
    assert input_seek_seconds > 0
    assert residual_seek_seconds == pytest.approx(0.25)
    assert 0 < residual_seek_seconds <= 0.25


@pytest.mark.parametrize("suffix, codec", [
    (".wav", "pcm_s16le"), (".flac", "flac"), (".mp3", "libmp3lame"), (".m4a", "aac"),
])
@pytest.mark.parametrize("start, end", [(0, 88_201), (44_100, 132_300), (44_101, 97_338)])
def test_encoder_stops_at_the_exclusive_segment_end(tmp_path, suffix, codec, start, end):
    # Runs ffmpeg: "-frames:a" counts packets, so a CUE track played on to the end of its album image.
    rate = 44_100
    executable = resolve_ffmpeg_executable()
    image = tmp_path / f"image{suffix}"
    subprocess.run(
        [executable, "-v", "error", "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate={rate}:duration=6",
         "-ac", "2", "-c:a", codec, str(image)],
        check=True, timeout=30,
    )

    command = open_command(image, start_frame=start, end_frame=end, sample_rate=rate)
    _stream, samples = client_samples(_open_transcoded(command, "original", executable), executable=executable)

    assert len(samples) // 2 == end - start


def test_an_encoder_that_exits_nonzero_fails_its_stream(monkeypatch):
    start_capturing(monkeypatch, lambda: FakeProcess(stderr=b"decoder exploded", returncode=23))

    with pytest.raises(RuntimeError, match="code 23"):
        read_stream(_open_transcoded(open_command(end_frame=96_000), "original", "ffmpeg-test"))


def test_cancel_terminates_drains_and_waits_for_the_exact_started_process(monkeypatch):
    class DrainObservedStream(asyncio.StreamReader):
        def __init__(self, drained: asyncio.Event) -> None:
            super().__init__()
            self._drained = drained

        async def read(self, n: int = -1) -> bytes:
            data = await super().read(n)
            if not data:
                self._drained.set()
            return data

    class StdoutDrainRequiredProcess(FakeProcess):
        def __init__(self) -> None:
            super().__init__()
            self.stdout_drained = asyncio.Event()
            self.wait_entered = asyncio.Event()
            self.stdout = DrainObservedStream(self.stdout_drained)
            self.stdout.feed_data(b"unread-flac")
            self.stdout.feed_eof()

        async def wait(self) -> int:
            self.wait_calls += 1
            self.wait_entered.set()
            await asyncio.wait_for(self.stdout_drained.wait(), timeout=1)
            self.returncode = self._exit_code
            return self._exit_code

    async def scenario() -> None:
        started = StdoutDrainRequiredProcess()
        unrelated = FakeProcess()
        start_capturing(monkeypatch, lambda: started)
        stream = await _open_transcoded(open_command(end_frame=96_000), "original", "ffmpeg-test")

        await stream.cancel()

        assert started.stdout.at_eof() is True
        assert started.wait_entered.is_set() is True
        assert started.stdout_drained.is_set() is True
        assert started.terminate_calls == 1
        assert started.wait_calls == 1
        assert unrelated.terminate_calls == 0
        assert unrelated.wait_calls == 0

    asyncio.run(scenario())


def _write_seek_fixture(path: Path, *, frames: int = 9_600) -> None:
    with wave.open(str(path), "wb") as output:
        output.setnchannels(2)
        output.setsampwidth(2)
        output.setframerate(SAMPLE_RATE)
        for frame in range(frames):
            sample = 12_000 if frame >= frames // 2 else 0
            output.writeframesraw(struct.pack("<hh", sample, sample))


def _decode_fixture(path: Path, *, start_frame: int, frames: int):
    command = open_command(path, start_frame=start_frame, end_frame=start_frame + frames)
    return client_samples(_open_transcoded(command, "original", resolve_ffmpeg_executable()))[1]


def test_lossless_seek_starts_at_the_requested_generated_sentinel(tmp_path):
    source = tmp_path / "sentinel.wav"
    _write_seek_fixture(source)

    samples = _decode_fixture(source, start_frame=4_800, frames=8)

    assert len(samples) == 16
    assert all(sample == pytest.approx(12_000 / 32_768, abs=0.002) for sample in samples)


def test_vbr_seek_is_codec_tolerant_around_requested_sentinel(tmp_path):
    imageio_ffmpeg = pytest.importorskip("imageio_ffmpeg")
    source = tmp_path / "sentinel.wav"
    encoded = tmp_path / "sentinel-vbr.mp3"
    _write_seek_fixture(source, frames=48_000)
    result = subprocess.run(
        [
            imageio_ffmpeg.get_ffmpeg_exe(),
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(source),
            "-codec:a",
            "libmp3lame",
            "-q:a",
            "4",
            str(encoded),
        ],
        capture_output=True,
        check=False,
    )
    if result.returncode:
        pytest.skip(f"bundled FFmpeg cannot encode MP3: {result.stderr.decode(errors='replace')}")

    samples = _decode_fixture(encoded, start_frame=24_000, frames=256)
    average = sum(samples) / len(samples)

    assert len(samples) == 512
    assert average == pytest.approx(12_000 / 32_768, abs=0.08)


@pytest.mark.parametrize("sample_rate", [22_050, 44_100, 48_000, 96_000])
def test_native_sample_rate_is_read_from_the_file(tmp_path, sample_rate):
    executable = resolve_ffmpeg_executable()
    if not executable:
        pytest.skip("ffmpeg is required")
    source = tmp_path / f"{sample_rate}.wav"
    with wave.open(str(source), "wb") as output:
        output.setnchannels(2)
        output.setsampwidth(2)
        output.setframerate(sample_rate)
        output.writeframes(b"\0" * 4 * sample_rate)

    assert read_native_sample_rate(source, ffmpeg_executable=executable) == sample_rate


@pytest.mark.parametrize("sample_rate", [22_050, 48_000])
def test_native_sample_rate_of_a_plain_mp3_comes_from_its_frames_without_starting_ffmpeg(
    tmp_path, monkeypatch, sample_rate
):
    executable = resolve_ffmpeg_executable()
    if not executable:
        pytest.skip("ffmpeg is required to make the fixture")
    source = tmp_path / f"{sample_rate}.mp3"
    subprocess.run(
        [executable, "-y", "-loglevel", "error", "-f", "lavfi",
         "-i", f"sine=frequency=440:duration=2:sample_rate={sample_rate}",
         "-ac", "2", "-c:a", "libmp3lame", "-b:a", "128k", str(source)],
        check=True,
    )

    def no_ffmpeg(*_args, **_kwargs):
        raise AssertionError("a plain MP3's rate is read from its frames, not by starting ffmpeg")

    monkeypatch.setattr("music_app.services.playback_pcm._probe_audio_stream", no_ffmpeg)
    mp3_stream_map.forget_stream_maps()
    try:
        assert read_native_sample_rate(source, ffmpeg_executable=executable) == sample_rate
    finally:
        mp3_stream_map.forget_stream_maps()

def test_encoder_refuses_to_declare_a_rate_other_than_the_files_own(tmp_path, monkeypatch):
    source = tmp_path / "48k.wav"
    _write_seek_fixture(source)

    async def unexpected_process(*_args, **_kwargs):
        raise AssertionError("ffmpeg must not start for a mismatched rate")

    monkeypatch.setattr("music_app.services.playback_encoded.start_child_process", unexpected_process)
    with pytest.raises(SampleRateMismatch, match="native rate"):
        asyncio.run(open_encoded_stream(
            open_command(source, sample_rate=44_100), codecs=frozenset({"flac"}), quality="original",
        ))
